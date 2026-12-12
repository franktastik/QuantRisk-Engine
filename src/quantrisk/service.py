"""Local HTTP access to persisted positions and deterministic replay."""

import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .controls import RiskBreach, RiskLimits
from .margin import IsolatedPosition, PositionRisk
from .market_data import MarketEvent, timestamp_ms
from .operations import ServiceMetrics
from .replay import ReplayTrace
from .store import PortfolioStore, PositionRevision, RecordingImport, StateConflict

DEFAULT_DB = "results/qr-003/portfolio.sqlite3"
NDJSON = "application/x-ndjson"
MAX_IMPORT_BYTES = 4 * 1024 * 1024
_LOGGER = logging.getLogger(__name__)
_DASHBOARD = Path(__file__).with_name("dashboard")
_DEFAULT_LIMITS = RiskLimits()


class PositionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    symbol: str
    quantity: float
    entry_price: float
    collateral: float
    maintenance_rate: float
    funding_paid: float = 0.0
    fees_paid: float = 0.0


class PositionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: Annotated[int, Field(ge=0, lt=2**63 - 1)]
    position: PositionInput


class Readiness(BaseModel):
    ready: bool
    reason: Literal["ready", "position_missing", "storage_unavailable"]
    position_revision: int | None = None


class ReplayPrices(BaseModel):
    mark: MarketEvent | None
    oracle: MarketEvent | None
    trade: MarketEvent | None


class EventCounts(BaseModel):
    applied_prices: int
    duplicate_prices: int
    out_of_order_trades: int
    disconnects: int


class SnapshotUnits(BaseModel):
    money: Literal["USD", "USDC"] | None
    price: str
    position_size: str


class RiskSnapshot(BaseModel):
    schema_version: Literal[1]
    as_of_ms: int
    source: Literal["synthetic", "hyperliquid-mainnet"] | None
    symbol: str
    units: SnapshotUnits
    prices: ReplayPrices
    events: EventCounts
    mark_freshness: Literal["missing", "fresh", "stale", "awaiting_mark"]
    mark_age_seconds: float | None
    mark_age_basis: Literal["local_receipt"] | None
    gap_since_mark: bool
    usable_mark: bool
    isolated_position_risk: PositionRisk | None
    risk_limit_breaches: list[RiskBreach]


class RiskResponse(BaseModel):
    position_revision: int
    snapshot: RiskSnapshot


class DashboardResponse(RiskResponse):
    marks: list[tuple[int, float, bool]]
    recovered_gaps: int
    max_mark_age_seconds: float
    max_leverage: float


def _require_media_type(request: Request, media_type: str) -> None:
    actual = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if actual != media_type:
        raise HTTPException(415, f"expected Content-Type {media_type}")


def create_app(db_path: Path | None = None) -> FastAPI:
    """Uvicorn factory using QUANTRISK_DB or a project-local SQLite file."""
    store = PortfolioStore(db_path if db_path is not None else Path(os.environ.get("QUANTRISK_DB", DEFAULT_DB)))
    metrics = ServiceMetrics()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await run_in_threadpool(store.initialize)
        yield

    app = FastAPI(title="QuantRisk Engine", version="1", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.mount("/dashboard-assets", StaticFiles(directory=_DASHBOARD), name="dashboard-assets")

    @app.get("/dashboard", include_in_schema=False)
    def dashboard_page() -> FileResponse:
        return FileResponse(_DASHBOARD / "index.html", headers={
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'",
        })

    @app.get("/metrics")
    def service_metrics() -> dict:
        return metrics.snapshot()

    @app.exception_handler(sqlite3.Error)
    async def storage_error(_: Request, exc: sqlite3.Error) -> JSONResponse:
        _LOGGER.warning("QuantRisk storage unavailable", exc_info=exc)
        return JSONResponse(status_code=503, content={"detail": "storage unavailable"})

    @app.exception_handler(RequestValidationError)
    async def request_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # A nonfinite JSON number may itself be the rejected input.
        details = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.get("/health/live")
    def liveness() -> dict[str, Literal["live"]]:
        return {"status": "live"}

    @app.get("/health/ready", responses={503: {"model": Readiness}})
    def readiness(response: Response) -> Readiness:
        try:
            revision = store.readiness_revision()
        except sqlite3.Error:
            response.status_code = 503
            return Readiness(ready=False, reason="storage_unavailable")
        if revision is None:
            response.status_code = 503
            return Readiness(ready=False, reason="position_missing")
        return Readiness(ready=True, reason="ready", position_revision=revision)

    @app.get("/position")
    def get_position() -> PositionRevision:
        position = store.get_position()
        if position is None:
            raise HTTPException(404, "position is not configured")
        return position

    @app.put("/position")
    def update_position(request: Request, update: PositionUpdate) -> PositionRevision:
        _require_media_type(request, "application/json")
        try:
            position = IsolatedPosition(**update.position.model_dump())
            return store.update_position(position, update.expected_revision)
        except StateConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/market-events", openapi_extra={"requestBody": {
        "required": True, "content": {NDJSON: {"schema": {"type": "string"}}},
    }})
    async def import_recording(request: Request) -> RecordingImport:
        _require_media_type(request, NDJSON)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_IMPORT_BYTES:
                raise HTTPException(413, "recording exceeds the 4 MiB import limit")
            body.extend(chunk)
        try:
            imported = await run_in_threadpool(store.import_recording, body.decode("utf-8"))
        except StateConflict as exc:
            metrics.failed("import_failures")
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            metrics.failed("import_failures")
            raise HTTPException(422, str(exc)) from exc
        except sqlite3.Error:
            metrics.failed("import_failures")
            raise
        metrics.imported(imported.records, imported.inserted)
        return imported

    def risk_snapshot(as_of_ms: int | None, limits: RiskLimits, trace: ReplayTrace | None = None) -> dict:
        if as_of_ms is None:
            as_of_ms = time.time_ns() // 1_000_000
        start = time.perf_counter()
        try:
            timestamp_ms(as_of_ms, "as_of_ms")
            result = store.risk(as_of_ms, limits, trace)
        except ValueError as exc:
            metrics.failed("risk_failures")
            raise HTTPException(422, str(exc)) from exc
        except sqlite3.Error:
            metrics.failed("risk_failures")
            raise
        if result is None:
            raise HTTPException(404, "position is not configured")
        metrics.calculated((time.perf_counter() - start) * 1000)
        revision, snapshot = result
        return {"position_revision": revision, "snapshot": snapshot}

    @app.get("/risk", response_model=RiskResponse)
    def get_risk(
        as_of_ms: int | None = None,
        max_mark_age_seconds: float = _DEFAULT_LIMITS.max_mark_age_seconds,
        max_leverage: float = _DEFAULT_LIMITS.max_leverage,
    ) -> dict:
        try:
            limits = RiskLimits(max_leverage, max_mark_age_seconds)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return risk_snapshot(as_of_ms, limits)

    @app.get("/dashboard/data", response_model=DashboardResponse)
    def dashboard_data(response: Response, as_of_ms: int | None = None) -> dict:
        response.headers["Cache-Control"] = "no-store"
        trace = ReplayTrace()
        return {
            **risk_snapshot(as_of_ms, _DEFAULT_LIMITS, trace),
            "marks": list(trace.marks),
            "recovered_gaps": trace.recoveries,
            "max_mark_age_seconds": _DEFAULT_LIMITS.max_mark_age_seconds,
            "max_leverage": _DEFAULT_LIMITS.max_leverage,
        }

    return app
