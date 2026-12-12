"""Read and validate versioned Hyperliquid mainnet margin metadata."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from urllib.request import Request, urlopen

from .market_data import market_symbol
from .tiered_margin import MarginTable

INFO_ENDPOINT = "https://api.hyperliquid.xyz/info"
SOURCE = "hyperliquid-mainnet"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class MarketMargin:
    table_id: int
    table: MarginTable


@dataclass(frozen=True)
class MarginSnapshot:
    fetched_at_utc: str
    metadata_sha256: str
    markets: Mapping[str, MarketMargin]

    def provenance(self) -> dict:
        return {"source": SOURCE, "fetched_at_utc": self.fetched_at_utc, "metadata_sha256": self.metadata_sha256}


def _fingerprint(metadata: dict) -> str:
    canonical = json.dumps(metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def fetch_margin_metadata() -> dict:
    request = Request(INFO_ENDPOINT, data=b'{"type":"meta"}', headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        if response.geturl() != INFO_ENDPOINT:
            raise ValueError("unexpected redirect when fetching mainnet metadata")
        body = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(body) > _MAX_RESPONSE_BYTES:
        raise ValueError("mainnet metadata exceeds the maximum response size")
    metadata = json.loads(body)
    return {
        "schema_version": 1,
        "source": SOURCE,
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "metadata_sha256": _fingerprint(metadata),
        "metadata": metadata,
    }


def _parse_market_tables(metadata: dict) -> Mapping[str, MarketMargin]:
    collateral_token = metadata.get("collateralToken", 0)
    if type(collateral_token) is not int or collateral_token != 0:
        raise ValueError("margin metadata must use the mainnet USDC collateral token")
    if not isinstance(metadata["universe"], list) or not isinstance(metadata["marginTables"], list):
        raise ValueError("margin metadata universe and marginTables must be arrays")

    explicit = {}
    for table_id, table in metadata["marginTables"]:
        if type(table_id) is not int or table_id < 50 or table_id in explicit:
            raise ValueError(f"invalid or duplicate explicit margin table ID: {table_id!r}")
        explicit[table_id] = MarginTable((tier["lowerBound"], tier["maxLeverage"]) for tier in table["marginTiers"])

    markets = {}
    symbols = set()
    for asset in metadata["universe"]:
        symbol = market_symbol(asset["name"])
        if symbol in symbols:
            raise ValueError(f"duplicate market symbol: {symbol}")
        symbols.add(symbol)
        delisted = asset.get("isDelisted", False)
        if type(delisted) is not bool:
            raise ValueError(f"invalid delisting flag for {symbol}")
        if delisted:
            continue
        leverage = asset["maxLeverage"]
        table_id = asset.get("marginTableId", leverage)
        if type(leverage) is not int or leverage < 1 or type(table_id) is not int or table_id < 1:
            raise ValueError(f"invalid leverage or margin table ID for {symbol}")
        table = MarginTable([(0, table_id)]) if table_id < 50 else explicit.get(table_id)
        if table is None or table.tiers[0].max_leverage != leverage:
            raise ValueError(f"missing or inconsistent margin table {table_id} for {symbol}")
        markets[symbol] = MarketMargin(table_id, table)
    if not markets:
        raise ValueError("margin metadata has no active markets")
    return MappingProxyType(markets)


def load_margin_snapshot(document: object) -> MarginSnapshot:
    if not isinstance(document, dict) or type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise ValueError("unsupported margin metadata schema version")
    if document.get("source") != SOURCE:
        raise ValueError("expected a Hyperliquid mainnet metadata snapshot")
    try:
        fetched_at = document["fetched_at_utc"]
        if datetime.fromisoformat(fetched_at).utcoffset() != timedelta(0):
            raise ValueError("margin metadata retrieval time must be in UTC")
        metadata = document["metadata"]
        digest = document["metadata_sha256"]
        if not isinstance(metadata, dict) or _fingerprint(metadata) != digest:
            raise ValueError("margin metadata checksum mismatch")
        markets = _parse_market_tables(metadata)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(f"invalid Hyperliquid margin metadata: {exc}") from exc
    return MarginSnapshot(fetched_at, digest, markets)


def write_new_snapshot(destination: Path, document: dict) -> None:
    """Publish a complete file without replacing an existing snapshot."""
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "snapshot.json"
        with staged.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(document, output, indent=2, allow_nan=False)
            output.write("\n")
        destination.hardlink_to(staged)
