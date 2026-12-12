import io
import json
import unittest
from contextlib import contextmanager
from threading import Event

from quantrisk.hyperliquid import FeedDisconnected, capture_market_data, parse_market_message
from quantrisk.margin import IsolatedPosition
from quantrisk.market_data import read_events
from quantrisk.replay import replay_report


def context_message(mark="51000", oracle="50975"):
    return {"channel": "activeAssetCtx", "data": {"coin": "BTC", "ctx": {
        "markPx": mark, "oraclePx": oracle, "midPx": "51025",
    }}}


TRADE_MESSAGE = {"channel": "trades", "data": [
    {"coin": "BTC", "px": "51200", "time": 99_000, "tid": 17},
]}


class MarketMessageTests(unittest.TestCase):
    def test_asset_context_keeps_mark_and_oracle_distinct_without_source_time(self):
        mark, oracle = parse_market_message(context_message(), "BTC", 100_000)
        self.assertEqual((mark.kind, mark.price), ("mark", 51_000))
        self.assertEqual((oracle.kind, oracle.price), ("oracle", 50_975))
        for event in (mark, oracle):
            self.assertEqual(event.received_at_ms, 100_000)
            self.assertIsNone(event.exchange_time_ms)
            self.assertIsNone(event.trade_id)

    def test_trade_retains_exchange_time_and_separate_receipt(self):
        event, = parse_market_message(TRADE_MESSAGE, "BTC", 100_000)
        self.assertEqual((event.kind, event.price), ("trade", 51_200))
        self.assertEqual((event.exchange_time_ms, event.trade_id, event.received_at_ms), (99_000, 17, 100_000))

    def test_invalid_or_unrelated_payloads(self):
        for message in (
            [], {}, {"channel": "trades", "data": {}},
            {"channel": "trades", "data": [{"coin": "BTC", "px": "50000", "time": True, "tid": 1}]},
            context_message(mark="nan"), context_message(mark=True), context_message(oracle="0"),
            {"channel": "activeAssetCtx", "data": {"coin": "BTC", "ctx": {"markPx": "51000"}}},
        ):
            with self.subTest(message=message), self.assertRaises(ValueError):
                parse_market_message(message, "BTC", 100_000)
        with self.assertRaisesRegex(ValueError, "unexpected symbol"):
            parse_market_message(TRADE_MESSAGE, "ETH", 100_000)
        for channel in ("subscriptionResponse", "pong", "allMids"):
            self.assertEqual(parse_market_message({"channel": channel}, "BTC", 100_000), ())
        with self.assertRaisesRegex(FeedDisconnected, "bad subscription"):
            parse_market_message({"channel": "error", "data": "bad subscription"}, "BTC", 100_000)


class FakeClock(Event):
    def __init__(self):
        super().__init__()
        self.seconds = 0.0
        self.waits = []

    def now(self):
        return self.seconds

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.seconds += timeout
        return self.is_set()


class FakeSocket:
    def __init__(self, clock, frames=(), *, pong=False):
        self.clock = clock
        self.frames = iter(frames)
        self.sent = []
        self.closed = False
        self.pong = pong
        self.pong_pending = False

    def send(self, message):
        data = json.loads(message)
        self.sent.append(data)
        if self.pong and data["method"] == "ping":
            self.pong_pending = True

    def recv(self, timeout):
        if self.pong_pending:
            self.pong_pending = False
            return '{"channel":"pong"}'
        frame = next(self.frames, None)
        if frame is None:
            self.clock.seconds += timeout
            raise TimeoutError
        self.clock.seconds += min(timeout, 1)
        if isinstance(frame, BaseException):
            raise frame
        return frame if isinstance(frame, str) else json.dumps(frame)


class CaptureTests(unittest.TestCase):
    def capture(self, clock, sockets, duration, target=None):
        target = io.StringIO() if target is None else target
        connections = iter(sockets)

        @contextmanager
        def fake_connection(timeout):
            socket = next(connections)
            try:
                yield socket
            finally:
                socket.closed = True

        result = capture_market_data(
            target, "BTC", duration, open_connection=fake_connection, stop=clock,
            clock=clock.now, utc_ms=lambda: 100_000,
        )
        target.seek(0)
        return result, target

    def test_malformed_frame_disconnect_resubscribe_and_recovery(self):
        clock = FakeClock()
        first = FakeSocket(clock, [context_message(), "invalid JSON", FeedDisconnected("socket closed")])
        second = FakeSocket(clock, [TRADE_MESSAGE, context_message(mark="52000")])
        result, recording = self.capture(clock, [first, second], duration=10)
        self.assertTrue(result.success)
        self.assertEqual((result.malformed_frames, result.disconnects, result.last_error), (1, 1, "socket closed"))
        self.assertEqual(result.prices, {"mark": 2, "oracle": 2, "trade": 1})
        self.assertEqual(clock.waits, [3])
        for socket in (first, second):
            self.assertTrue(socket.closed)
            self.assertEqual(socket.sent, [
                {"method": "subscribe", "subscription": {"type": channel, "coin": "BTC"}}
                for channel in ("activeAssetCtx", "trades")
            ])
        events = list(read_events(recording))
        self.assertEqual([event.kind for event in events], ["mark", "oracle", "disconnect", "trade", "mark", "oracle"])

        position = IsolatedPosition("BTC", 1, 50_000, 15_000, 0.01)
        recording.seek(0)
        during_gap = replay_report(recording, position, as_of_ms=events[3].received_at_ms)
        self.assertFalse(during_gap["usable_mark"])
        self.assertIn("FEED_GAP", [breach["code"] for breach in during_gap["risk_limit_breaches"]])
        recording.seek(0)
        recovered = replay_report(recording, position, as_of_ms=result.ended_at_ms)
        self.assertTrue(recovered["usable_mark"])
        self.assertEqual(recovered["isolated_position_risk"]["unrealized_pnl"], 2_000)

    def test_heartbeat_receipt_and_missing_pong(self):
        for pong in (False, True):
            with self.subTest(pong=pong):
                clock = FakeClock()
                socket = FakeSocket(clock, pong=pong)
                result, recording = self.capture(clock, [socket], duration=32)
                self.assertIn({"method": "ping"}, socket.sent)
                self.assertTrue(socket.closed)
                self.assertFalse(result.success)
                self.assertEqual(result.disconnects, int(not pong))
                if not pong:
                    self.assertEqual(result.last_error, "heartbeat response timed out")
                    self.assertEqual([event.kind for event in read_events(recording)], ["disconnect"])

    def test_interrupt_closes_socket_and_preserves_flushed_records(self):
        clock = FakeClock()
        socket = FakeSocket(clock, [context_message(), KeyboardInterrupt()])
        result, recording = self.capture(clock, [socket], duration=10)
        self.assertTrue(socket.closed)
        self.assertTrue(result.interrupted)
        self.assertFalse(result.success)
        self.assertEqual([event.kind for event in read_events(recording)], ["mark", "oracle"])

    def test_write_failure_closes_socket_without_retrying(self):
        class FullTarget(io.StringIO):
            def flush(self):
                raise OSError("disk full")

        clock = FakeClock()
        socket = FakeSocket(clock, [context_message()])
        with self.assertRaisesRegex(ValueError, "cannot write event log: disk full"):
            self.capture(clock, [socket], duration=10, target=FullTarget())
        self.assertTrue(socket.closed)
        self.assertEqual(clock.waits, [])
