"""SQLite persistence for one isolated position and its recorded market stream."""

import hashlib
import io
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .controls import RiskLimits
from .margin import IsolatedPosition
from .market_data import market_symbol, read_events, write_event
from .replay import ReplayTrace, replay_report

_SCHEMA_VERSION = 1
_LATEST_POSITION = "SELECT revision, payload FROM positions ORDER BY revision DESC LIMIT 1"
_LATEST_BATCH = "SELECT source, symbol, last_receipt_ms FROM recordings ORDER BY sequence DESC LIMIT 1"


class StateConflict(ValueError):
    """The proposed write conflicts with committed state."""


@dataclass(frozen=True)
class PositionRevision:
    revision: int
    position: IsolatedPosition


@dataclass(frozen=True)
class RecordingImport:
    sha256: str
    records: int
    inserted: bool


class PortfolioStore:
    def __init__(self, path: Path):
        self.path = path.resolve()

    @contextmanager
    def _transaction(self, *, write: bool = False, create: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if create else "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(write=True, create=True) as db:
            version, = db.execute("PRAGMA user_version").fetchone()
            if version == _SCHEMA_VERSION:
                db.execute(_LATEST_POSITION).fetchone()
                db.execute(_LATEST_BATCH).fetchone()
                return
            if version != 0 or db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise ValueError(f"unsupported or non-QuantRisk SQLite database: {self.path}")
            db.execute("""
                CREATE TABLE positions (
                    revision INTEGER PRIMARY KEY,
                    payload TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE recordings (
                    sequence INTEGER PRIMARY KEY,
                    fingerprint TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    last_receipt_ms INTEGER NOT NULL,
                    ndjson TEXT NOT NULL
                )
            """)
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def readiness_revision(self) -> int | None:
        with self._transaction() as db:
            db.execute(_LATEST_BATCH).fetchone()
            row = db.execute(_LATEST_POSITION).fetchone()
            return row[0] if row is not None else None

    def get_position(self) -> PositionRevision | None:
        with self._transaction() as db:
            row = db.execute(_LATEST_POSITION).fetchone()
            return PositionRevision(row[0], IsolatedPosition(**json.loads(row[1]))) if row else None

    def update_position(self, position: IsolatedPosition, expected_revision: int) -> PositionRevision:
        market_symbol(position.symbol)
        if type(expected_revision) is not int or not 0 <= expected_revision < 2**63 - 1:
            raise ValueError("expected_revision must be a nonnegative SQLite revision with room to increment")
        payload = json.dumps(asdict(position), sort_keys=True, allow_nan=False)
        revision = expected_revision + 1
        with self._transaction(write=True) as db:
            latest = db.execute(_LATEST_POSITION).fetchone()
            current_revision = latest[0] if latest is not None else 0
            if expected_revision != current_revision:
                existing = db.execute("SELECT payload FROM positions WHERE revision = ?", (revision,)).fetchone()
                if existing is not None and existing[0] == payload:
                    return PositionRevision(revision, position)
                raise StateConflict(f"expected revision {expected_revision}; current revision is {current_revision}")

            recording = db.execute(_LATEST_BATCH).fetchone()
            if recording is not None and recording[1] != position.symbol:
                raise StateConflict(f"position symbol must match the recorded stream ({recording[1]})")
            db.execute("INSERT INTO positions VALUES (?, ?)", (revision, payload))
        return PositionRevision(revision, position)

    def import_recording(self, recording: str) -> RecordingImport:
        events = read_events(io.StringIO(recording))
        first = next(events, None)
        if first is None:
            raise ValueError("recording must contain at least one event")
        canonical = io.StringIO()
        write_event(canonical, first)
        count = 1
        last = first
        for last in events:
            write_event(canonical, last)
            count += 1
        ndjson = canonical.getvalue()
        fingerprint = hashlib.sha256(ndjson.encode("utf-8")).hexdigest()

        with self._transaction(write=True) as db:
            if db.execute("SELECT 1 FROM recordings WHERE fingerprint = ?", (fingerprint,)).fetchone():
                return RecordingImport(fingerprint, count, inserted=False)
            position_row = db.execute(_LATEST_POSITION).fetchone()
            if position_row is not None and json.loads(position_row[1])["symbol"] != first.symbol:
                raise StateConflict("recording symbol must match the current position")
            previous = db.execute(_LATEST_BATCH).fetchone()
            if previous is not None:
                source, symbol, last_receipt_ms = previous
                if (first.source, first.symbol) != (source, symbol):
                    raise StateConflict("recording must continue the existing source and symbol")
                if first.received_at_ms < last_receipt_ms:
                    raise StateConflict("recording starts before the last committed receipt")
            db.execute(
                "INSERT INTO recordings (fingerprint, source, symbol, last_receipt_ms, ndjson) VALUES (?, ?, ?, ?, ?)",
                (fingerprint, first.source, first.symbol, last.received_at_ms, ndjson),
            )
        return RecordingImport(fingerprint, count, inserted=True)

    def risk(self, as_of_ms: int, limits: RiskLimits, trace: ReplayTrace | None = None) -> tuple[int, dict] | None:
        with self._transaction() as db:
            row = db.execute(_LATEST_POSITION).fetchone()
            if row is None:
                return None
            position = IsolatedPosition(**json.loads(row[1]))
            recordings = db.execute("SELECT ndjson FROM recordings ORDER BY sequence")
            lines = (line for (recording,) in recordings for line in io.StringIO(recording))
            return row[0], replay_report(lines, position, as_of_ms=as_of_ms, limits=limits, trace=trace)
