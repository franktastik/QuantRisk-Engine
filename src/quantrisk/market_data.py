"""Versioned records for a single public perpetual market-data stream."""

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, TextIO

from ._validation import finite_number

SCHEMA_VERSION = 1
PRICE_KINDS = ("mark", "oracle", "trade")
SOURCES = ("hyperliquid-mainnet", "synthetic")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_TIMESTAMP_MS = 253_402_300_799_999
_SYMBOL = re.compile(r"[A-Za-z0-9]{1,32}")


def timestamp_ms(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_TIMESTAMP_MS:
        raise ValueError(f"{name} must be a nonnegative UTC epoch millisecond integer")
    return value


def as_datetime(value: int) -> datetime:
    return _EPOCH + timedelta(milliseconds=value)


def market_symbol(value: str) -> str:
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value):
        raise ValueError("symbol must be an unprefixed perpetual coin name")
    return value


@dataclass(frozen=True)
class MarketEvent:
    kind: Literal["mark", "oracle", "trade", "disconnect"]
    symbol: str
    source: Literal["hyperliquid-mainnet", "synthetic"]
    received_at_ms: int
    price: float | None = None
    exchange_time_ms: int | None = None
    trade_id: int | None = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported market-data schema version: {self.schema_version!r}")
        if self.source not in SOURCES:
            raise ValueError(f"invalid market-data source: {self.source!r}")
        market_symbol(self.symbol)
        timestamp_ms(self.received_at_ms, "received_at_ms")
        if self.kind in PRICE_KINDS:
            price = finite_number(self.price, "price")
            if price <= 0:
                raise ValueError("price must be positive")
            object.__setattr__(self, "price", price)
        elif self.kind != "disconnect" or self.price is not None:
            raise ValueError("invalid market-data event kind or disconnect price")
        if self.kind == "trade":
            timestamp_ms(self.exchange_time_ms, "exchange_time_ms")
            if type(self.trade_id) is not int or not 0 <= self.trade_id < 2**50:
                raise ValueError("trade_id must be a nonnegative 50-bit integer")
        elif self.exchange_time_ms is not None or self.trade_id is not None:
            raise ValueError("only trades carry exchange time and trade identity in schema version 1")


def write_event(target: TextIO, event: MarketEvent) -> None:
    target.write(json.dumps(asdict(event), allow_nan=False, separators=(",", ":")) + "\n")


def read_events(source: Iterable[str]) -> Iterator[MarketEvent]:
    """Read in recorded order. Fail closed on unsupported or damaged records."""
    previous_receipt = -1
    stream = None
    for line_number, line in enumerate(source, 1):
        try:
            if not line.endswith("\n"):
                raise ValueError("incomplete NDJSON record (missing newline)")
            data = json.loads(line)
            if not isinstance(data, dict) or "schema_version" not in data:
                raise ValueError("expected a versioned event object")
            event = MarketEvent(**data)
            key = (event.source, event.symbol)
            if stream is not None and key != stream:
                raise ValueError("one recording must contain one source and symbol")
            if event.received_at_ms < previous_receipt:
                raise ValueError("receipt times must be nondecreasing")
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f"event log line {line_number}: {exc}") from exc
        previous_receipt = event.received_at_ms
        stream = key
        yield event
