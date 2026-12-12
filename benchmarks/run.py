"""Reproduce the local QR-006 latency and throughput baseline."""

import argparse
import hashlib
import io
import json
import math
import os
import platform
import random
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import cycle
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from quantrisk.controls import RiskLimits
from quantrisk.margin import IsolatedPosition, evaluate_position
from quantrisk.market_data import MarketEvent, write_event
from quantrisk.risk import TailRisk, historical_risk, normal_risk
from quantrisk.store import PortfolioStore

SEED = 64006
START_MS = 1767268800000
CONFIDENCE = 0.99
POSITION = IsolatedPosition("BTC", 1.5, 50_000, 30_000, 0.0125, funding_paid=5, fees_paid=10)


@dataclass(frozen=True)
class Workload:
    name: str
    boundary: str
    unit: str
    units_per_sample: int
    sample: Callable[[], int]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _timed(call: Callable, verify: Callable) -> int:
    start = time.perf_counter_ns()
    result = call()
    elapsed = time.perf_counter_ns() - start
    verify(result)
    if elapsed <= 0:
        raise RuntimeError("timer returned a nonpositive duration")
    return elapsed


def _percentiles(samples: list[int]) -> dict[str, int | None]:
    ordered = sorted(samples)
    return {
        f"p{q}": ordered[math.ceil(q * len(ordered) / 100) - 1] if ordered else None
        for q in (50, 95, 99)
    }


def _statistics(samples: list[int], units_per_sample: int) -> dict:
    elapsed = sum(samples)
    rate = len(samples) * 1_000_000_000 / elapsed if elapsed else None
    return {
        "latency_ns": _percentiles(samples),
        "operations_per_second": rate,
        "work_units_per_second": rate * units_per_sample if rate is not None else None,
    }


def measure(workloads: list[Workload], *, rounds: int, warmup: int, samples: int) -> list[dict]:
    results = [{"rounds": [], "failure_examples": []} for _ in workloads]
    for round_index in range(rounds):
        order = list(range(len(workloads)))
        offset = round_index % len(order)
        for index in order[offset:] + order[:offset]:
            workload, result = workloads[index], results[index]
            failures = warmup_failures = 0
            durations = []
            for attempt in range(warmup + samples):
                try:
                    elapsed = workload.sample()
                except Exception as exc:
                    if attempt < warmup:
                        warmup_failures += 1
                    else:
                        failures += 1
                    if len(result["failure_examples"]) < 3:
                        result["failure_examples"].append(f"{type(exc).__name__}: {exc}")
                else:
                    if attempt >= warmup:
                        durations.append(elapsed)
            result["rounds"].append({
                "round": round_index + 1,
                "failed_samples": failures,
                "warmup_failures": warmup_failures,
                "samples_ns": durations,
                **_statistics(durations, workload.units_per_sample),
            })

    for workload, result in zip(workloads, results, strict=True):
        durations = [ns for group in result["rounds"] for ns in group["samples_ns"]]
        medians = [group["latency_ns"]["p50"] for group in result["rounds"]
                   if group["latency_ns"]["p50"] is not None]
        result.update(
            name=workload.name,
            boundary=workload.boundary,
            work_unit=workload.unit,
            units_per_sample=workload.units_per_sample,
            successful_samples=len(durations),
            failed_samples=sum(group["failed_samples"] for group in result["rounds"]),
            warmup_failures=sum(group["warmup_failures"] for group in result["rounds"]),
            round_p50_range_ns=[min(medians), max(medians)] if medians else None,
            median_round_p50_ns=statistics.median(medians) if medians else None,
            **_statistics(durations, workload.units_per_sample),
        )
    return results


def _recording(size: int) -> tuple[str, float]:
    target = io.StringIO()
    mark = 0.0
    for index in range(size):
        stamp = START_MS + 250 * index
        kind = ("mark", "oracle", "trade")[index % 3]
        if kind == "mark":
            mark = 50_000 + (index % 113) / 4
        price = mark + {"mark": 0, "oracle": -3, "trade": 2}[kind]
        event = MarketEvent(
            kind, "BTC", "synthetic", stamp, price,
            exchange_time_ms=stamp - 50 if kind == "trade" else None,
            trade_id=index + 1 if kind == "trade" else None,
        )
        write_event(target, event)
    return target.getvalue(), mark


def _check_position(result, mark: float) -> None:
    pnl = 1.5 * (mark - 50_000)
    _require(result.unrealized_pnl == pnl and result.equity == 29_985 + pnl
             and result.signed_exposure == 1.5 * mark
             and math.isclose(result.maintenance_required, 1.5 * mark / 80, rel_tol=1e-12),
             "valuation values disagree with the fixed position")


def _check_snapshot(snapshot: dict, size: int, mark: float) -> None:
    _require(snapshot["usable_mark"] and snapshot["events"]["applied_prices"] == size
             and snapshot["prices"]["mark"]["price"] == mark
             and snapshot["isolated_position_risk"]["equity"] == 29_985 + 1.5 * (mark - 50_000),
             "persisted replay differs from the synthetic recording")


def _case_import(directory: Path, recording: str, size: int) -> Workload:
    expected_hash = hashlib.sha256(recording.encode("utf-8")).hexdigest()

    def sample() -> int:
        with tempfile.TemporaryDirectory(dir=directory) as isolated:
            path = Path(isolated) / "ingest.sqlite3"
            store = PortfolioStore(path)
            store.initialize()
            store.update_position(POSITION, 0)

            def verify(result) -> None:
                _require(result.inserted and result.records == size, "import did not insert the requested batch")
                with closing(sqlite3.connect(path)) as db:
                    rows = db.execute("SELECT ndjson FROM recordings").fetchall()
                _require(len(rows) == 1 and hashlib.sha256(rows[0][0].encode("utf-8")).hexdigest() == expected_hash,
                         "SQLite readback did not match the submitted NDJSON")

            return _timed(lambda: store.import_recording(recording), verify)

    return Workload("SQLite ingestion", "Validate, normalize, hash and commit one NDJSON batch",
                    "records", size, sample)


def _case_mark() -> Workload:
    sequence = cycle(50_000 + index / 4 for index in range(113))

    def sample() -> int:
        mark = next(sequence)
        return _timed(lambda: evaluate_position(POSITION, mark), lambda result: _check_position(result, mark))

    return Workload("Per-mark valuation", "One constant-rate isolated position at a new mark",
                    "valuations", 1, sample)


def _case_tail(size: int, model: str) -> Workload:
    # Shuffled equally spaced inputs permit closed-form reference calculations.
    start = -(size // 2)
    ordered = range(start, start + size)
    losses = list(ordered)
    random.Random(SEED).shuffle(losses)
    if model == "Historical":
        rank = (99 * size + 99) // 100
        tail_mass = size / 100
        whole = int(tail_mass)
        highest = ordered[-1]
        tail_sum = whole * (2 * highest - whole + 1) / 2
        expected_var = ordered[rank - 1]
        expected_es = (tail_sum + (tail_mass - whole) * (highest - whole)) / tail_mass
        operation = historical_risk
    else:
        mean = (ordered[0] + ordered[-1]) / 2
        sample_stddev = math.sqrt(size * (size + 1) / 12)
        normal_quantile_99 = 2.3263478740408408
        normal_tail_mean_99 = 2.665214220345807
        expected_var = mean + sample_stddev * normal_quantile_99
        expected_es = mean + sample_stddev * normal_tail_mean_99
        operation = normal_risk

    def verify(result: TailRisk) -> None:
        _require(result.observations == size and result.confidence == CONFIDENCE
                 and math.isclose(result.var, expected_var, rel_tol=1e-12, abs_tol=1e-12)
                 and math.isclose(result.expected_shortfall, expected_es, rel_tol=1e-12, abs_tol=1e-12),
                 f"{model} VaR/ES failed the analytic reference")

    return Workload(f"{model} VaR/ES", "Calculate 99% VaR and expected shortfall on prebuilt losses",
                    "loss observations", size, lambda: _timed(lambda: operation(losses, CONFIDENCE), verify))


@contextmanager
def _dashboard_server(directory: Path, database: Path) -> Iterator[Callable[[str], tuple[int, bytes]]]:
    log_path = directory / "uvicorn.log"
    opener = build_opener(ProxyHandler({}))
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "quantrisk.service:create_app",
             "--factory", "--host", "127.0.0.1", "--port", "0"],
            env={**os.environ, "QUANTRISK_DB": str(database)},
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process.poll() is None:
                url = re.search(r"Uvicorn running on (http://127\.0\.0\.1:[0-9]+)", log_path.read_text(encoding="utf-8"))
                if url is not None:
                    def get(path: str) -> tuple[int, bytes]:
                        with opener.open(url[1] + path, timeout=5) as response:
                            return response.status, response.read()

                    status, payload = get("/health/live")
                    _require(status == 200 and json.loads(payload)["status"] == "live", "dashboard server did not start")
                    yield get
                    return
                time.sleep(0.03)
            raise RuntimeError(log_path.read_text(encoding="utf-8"))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def _load_average() -> list[float] | None:
    try:
        return [round(value, 3) for value in os.getloadavg()]
    except (AttributeError, OSError):
        return None


def _command_output(*args: str) -> str | None:
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _machine() -> dict:
    cpu = platform.processor() or platform.machine()
    memory = None
    if sys.platform == "darwin":
        cpu = _command_output("sysctl", "-n", "machdep.cpu.brand_string") or cpu
        raw_memory = _command_output("sysctl", "-n", "hw.memsize")
        memory = int(raw_memory) if raw_memory and raw_memory.isdigit() else None
    elif sys.platform == "linux":
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
            model = re.search(r"^model name\s*:\s*(.+)$", text, re.MULTILINE)
            cpu = model[1] if model else cpu
            memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            pass
    return {
        "os": platform.system(), "os_release": platform.release(), "architecture": platform.machine(),
        "cpu": cpu, "logical_cpus": os.cpu_count(), "memory_bytes": memory,
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "revision": _command_output("git", "rev-parse", "HEAD"),
        "clean_tracked_tree": _command_output("git", "status", "--porcelain", "--untracked-files=no") == "",
    }


def _run(args: argparse.Namespace) -> dict:
    recording, mark = _recording(args.records)
    as_of = START_MS + 250 * args.records
    limits = RiskLimits()
    machine = _machine()
    began = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = _load_average()
    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="quantrisk-bench-")))
        replay_store = PortfolioStore(directory / "replay.sqlite3")
        replay_store.initialize()
        replay_store.update_position(POSITION, 0)
        replay_store.import_recording(recording)

        def verify_replay(response) -> None:
            revision, snapshot = response
            _require(revision == 1, "unexpected position revision in replay")
            _check_snapshot(snapshot, args.records, mark)

        def replay_sample() -> int:
            return _timed(lambda: replay_store.risk(as_of, limits), verify_replay)

        workloads = [
            _case_import(directory, recording, args.records),
            _case_mark(),
            Workload("Full SQLite replay", "Read persisted events, replay all of them and value the last mark",
                     "records", args.records, replay_sample),
            _case_tail(args.losses, "Historical"),
            _case_tail(args.losses, "Normal"),
        ]
        if args.http:
            get = stack.enter_context(_dashboard_server(directory, replay_store.path))

            def verify_http(response) -> None:
                status, payload = response
                data = json.loads(payload)
                _require(status == 200 and data["position_revision"] == 1
                         and len(data["marks"]) == min(120, (args.records + 2) // 3),
                         "unexpected HTTP status, revision or mark history")
                _check_snapshot(data["snapshot"], args.records, mark)

            def http_sample() -> int:
                return _timed(lambda: get(f"/dashboard/data?as_of_ms={as_of}"), verify_http)

            workloads.append(Workload("Dashboard HTTP request", "Loopback GET, SQLite replay and response-body read",
                                      "requests", 1, http_sample))
        results = measure(workloads, rounds=args.rounds, warmup=args.warmup, samples=args.samples)

    return {
        "schema_version": 1, "data": "synthetic single-symbol BTC", "started_at_utc": began,
        "ended_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "machine": machine,
        "load_average_before": before, "load_average_after": _load_average(),
        "timer": "perf_counter_ns", "timer_resolution_seconds": time.get_clock_info("perf_counter").resolution,
        "percentile_method": "nearest rank on successful samples; pooled across rounds",
        "workload": {
            "seed": SEED, "recording_records": args.records, "recording_bytes": len(recording.encode("utf-8")),
            "recording_sha256": hashlib.sha256(recording.encode("utf-8")).hexdigest(),
            "risk_losses": args.losses, "confidence": CONFIDENCE, "rounds": args.rounds,
            "warmup_per_round": args.warmup, "samples_per_round": args.samples,
            "request_concurrency": 1, "http": args.http,
        },
        "failures": sum(result["failed_samples"] + result["warmup_failures"] for result in results),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=3_000)
    parser.add_argument("--losses", type=int, default=4_096)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--samples", type=int, default=101)
    parser.add_argument("--http", action="store_true", help="also measure the dashboard on a loopback Uvicorn process")
    parser.add_argument("--output", type=Path, help="write JSON here instead of stdout")
    args = parser.parse_args(argv)
    if min(args.records, args.losses) < 2 or min(args.rounds, args.samples) < 1 or args.warmup < 0:
        parser.error("requires at least two records and losses, positive rounds and samples, and nonnegative warmup")
    result = _run(args)
    payload = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.output is None:
        sys.stdout.write(payload)
    else:
        args.output.write_text(payload, encoding="utf-8")
    return int(result["failures"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
