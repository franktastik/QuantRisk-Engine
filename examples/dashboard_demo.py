"""Import a deterministic synthetic portfolio into a running local API."""

import argparse
import json
import math
from urllib.parse import urlencode
from urllib.request import Request, urlopen

START_MS = 1767268800000
STEP_MS = 5_000
MARK_COUNT = 49


def recording() -> bytes:
    events = []

    def append(kind, stamp, price=None, event_time=None, trade_id=None):
        events.append({
            "schema_version": 1, "source": "synthetic", "symbol": "BTC", "kind": kind,
            "received_at_ms": stamp, "price": price, "exchange_time_ms": event_time, "trade_id": trade_id,
        })

    for index in range(MARK_COUNT):
        stamp = START_MS + index * STEP_MS
        mark = round(66_400 + index * 47 + 230 * math.sin(index / 3) + 108 * math.sin(index * 1.7), 2)
        if index in (18, 30):
            append("disconnect", stamp)
            continue
        append("mark", stamp, mark)
        append("oracle", stamp, round(mark - 18.5, 2))
        append("trade", stamp, round(mark + 7.25, 2), stamp - 250, index + 1)
    return b"".join((json.dumps(event) + "\n").encode() for event in events)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    position = {
        "symbol": "BTC", "quantity": 1.5, "entry_price": 65000,
        "collateral": 27000, "maintenance_rate": 0.0125,
        "fees_paid": 22, "funding_paid": 4,
    }

    def send(path, method, media, body):
        request = Request(base + path, data=body, method=method, headers={"Content-Type": media})
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    send("/position", "PUT", "application/json", json.dumps({
        "expected_revision": 0, "position": position,
    }).encode())
    imported = send("/market-events", "POST", "application/x-ndjson", recording())
    last = START_MS + (MARK_COUNT - 1) * STEP_MS
    states = {"fresh": last + 2_000, "gap": START_MS + 30 * STEP_MS + 2_000, "stale": last + 45_000}
    print(f"Imported {imported['records']} synthetic records.")
    print(f"{base}/dashboard?{urlencode({**states, 'as_of_ms': states['fresh']})}")


if __name__ == "__main__":
    main()
