"""Read-only WebSocket capture for one Hyperliquid mainnet perpetual."""

import json
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from threading import Event
from typing import Protocol, TextIO

from .market_data import PRICE_KINDS, MarketEvent, market_symbol, write_event

ENDPOINT = "wss://api.hyperliquid.xyz/ws"
SOURCE = "hyperliquid-mainnet"
CHANNELS = ("activeAssetCtx", "trades")
HEARTBEAT_SECONDS = 20
PONG_TIMEOUT_SECONDS = 10


class MarketSocket(Protocol):
    def send(self, message: str) -> None: ...

    def recv(self, timeout: float) -> str | bytes: ...


class FeedDisconnected(Exception):
    """The transport broke or the exchange rejected the subscription."""


def _wire_price(value: object) -> float:
    if type(value) not in (int, float, str):
        raise ValueError("price must be a number or a numeric string")
    try:
        return float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError("invalid price") from exc


def parse_market_message(message: object, symbol: str, receipt_ms: int) -> tuple[MarketEvent, ...]:
    """Normalize a public message. A malformed batch is rejected as a unit."""
    try:
        if not isinstance(message, dict) or not isinstance(message.get("channel"), str):
            raise ValueError("expected a WebSocket channel envelope")
        channel = message["channel"]
        if channel == "error":
            raise FeedDisconnected(f"exchange rejected the stream: {str(message.get('data'))[:200]}")
        if channel == "activeAssetCtx":
            data = message["data"]
            if data["coin"] != symbol:
                raise ValueError("asset context has an unexpected symbol")
            context = data["ctx"]
            return (
                MarketEvent("mark", symbol, SOURCE, receipt_ms, _wire_price(context["markPx"])),
                MarketEvent("oracle", symbol, SOURCE, receipt_ms, _wire_price(context["oraclePx"])),
            )
        if channel == "trades":
            trades = message["data"]
            if not isinstance(trades, list):
                raise ValueError("expected an array of trades")
            records = []
            for trade in trades:
                if trade["coin"] != symbol:
                    raise ValueError("trade has an unexpected symbol")
                records.append(MarketEvent(
                    "trade", symbol, SOURCE, receipt_ms, _wire_price(trade["px"]),
                    exchange_time_ms=trade["time"], trade_id=trade["tid"],
                ))
            return tuple(records)
        return ()
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError("invalid market-data payload") from exc


@dataclass
class CaptureResult:
    started_at_ms: int
    ended_at_ms: int = 0
    prices: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PRICE_KINDS, 0))
    disconnects: int = 0
    malformed_frames: int = 0
    last_error: str | None = None
    interrupted: bool = False
    current_prices: list[str] = field(default_factory=list)
    last_mark_at_ms: int | None = None

    @property
    def success(self) -> bool:
        return (
            not self.interrupted
            and len(self.current_prices) == len(PRICE_KINDS)
            and self.last_mark_at_ms is not None
            and self.ended_at_ms - self.last_mark_at_ms <= 30_000
        )


def public_connector() -> Callable[[float], AbstractContextManager[MarketSocket]]:
    """Load the optional transport only when the caller opts in to live capture."""
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    @contextmanager
    def open_connection(timeout: float):
        try:
            with connect(
                ENDPOINT, open_timeout=timeout, close_timeout=1, ping_interval=None,
                max_size=1_048_576,
            ) as socket:
                yield socket
        except (OSError, WebSocketException) as exc:
            raise FeedDisconnected(str(exc) or type(exc).__name__) from exc

    return open_connection


def capture_market_data(
    target: TextIO, symbol: str, seconds: float, *,
    open_connection: Callable[[float], AbstractContextManager[MarketSocket]],
    stop: Event | None = None,
    clock: Callable[[], float] = time.monotonic,
    utc_ms: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
) -> CaptureResult:
    """Record validated events and feed gaps. Retry on transport errors until the deadline."""
    market_symbol(symbol)
    if not 1 <= seconds <= 300:
        raise ValueError("capture duration must be between 1 and 300 seconds")
    stop = stop if stop is not None else Event()
    started = clock()
    deadline = started + seconds
    result = CaptureResult(started_at_ms=utc_ms())
    observed = set()
    retry_delay = 3

    def receipt(now: float) -> int:
        # Anchor local UTC at startup and measure elapsed time monotonically.
        return result.started_at_ms + int((now - started) * 1_000)

    def record(event: MarketEvent) -> None:
        try:
            write_event(target, event)
            target.flush()
        except OSError as exc:
            raise ValueError(f"cannot write event log: {exc}") from exc

    try:
        while not stop.is_set() and (remaining := deadline - clock()) > 0:
            try:
                with open_connection(min(remaining, 5)) as socket:
                    for channel in CHANNELS:
                        socket.send(json.dumps({
                            "method": "subscribe", "subscription": {"type": channel, "coin": symbol},
                        }))
                    next_ping = clock() + HEARTBEAT_SECONDS
                    pong_due = None
                    while not stop.is_set() and (now := clock()) < deadline:
                        if pong_due is not None and now >= pong_due:
                            raise FeedDisconnected("heartbeat response timed out")
                        if now >= next_ping:
                            socket.send('{"method":"ping"}')
                            next_ping = now + HEARTBEAT_SECONDS
                            pong_due = now + PONG_TIMEOUT_SECONDS
                        wake_at = min(deadline, next_ping, pong_due or deadline)
                        try:
                            frame = socket.recv(timeout=min(1, wake_at - now))
                        except TimeoutError:
                            continue
                        received = receipt(clock())
                        try:
                            message = json.loads(frame)
                            if isinstance(message, dict) and message.get("channel") == "pong":
                                pong_due = None
                            events = parse_market_message(message, symbol, received)
                        except (ValueError, RecursionError):
                            result.malformed_frames += 1
                            continue
                        for event in events:
                            record(event)
                            result.prices[event.kind] += 1
                            observed.add(event.kind)
                            if event.kind == "mark":
                                result.last_mark_at_ms = received
                                retry_delay = 3
            except FeedDisconnected as exc:
                result.disconnects += 1
                result.last_error = str(exc)
                observed.clear()
                result.last_mark_at_ms = None
                record(MarketEvent("disconnect", symbol, SOURCE, receipt(clock())))
                stop.wait(min(retry_delay, max(0, deadline - clock())))
                retry_delay = min(2 * retry_delay, 15)
    except KeyboardInterrupt:
        result.interrupted = True
    result.interrupted = result.interrupted or stop.is_set()
    result.current_prices = sorted(observed)
    result.ended_at_ms = receipt(clock())
    return result
