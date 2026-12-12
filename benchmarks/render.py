"""Render benchmark JSON as two local evidence pages for browser screenshots."""

import argparse
import json
from html import escape
from pathlib import Path

CSS = """
:root { color-scheme: light; font: 16px/1.5 system-ui, sans-serif; color: #172820; background: #edf2eb; }
* { box-sizing: border-box; }
body { margin: 0; }
header { background: #11291f; color: #edf7ec; }
.bar, main { width: min(1200px, calc(100% - 64px)); margin: 0 auto; }
.bar { display: flex; justify-content: space-between; align-items: center; min-height: 64px; }
.brand { font-weight: 720; letter-spacing: -.025em; }
nav { display: flex; gap: 20px; font-size: .85rem; }
a { color: inherit; text-decoration: none; }
a:hover, a[aria-current] { text-decoration: underline; text-underline-offset: .3em; }
main { padding: 38px 0 32px; }
h1 { margin: 6px 0 12px; font-size: clamp(2.1rem, 5vw, 3.45rem); line-height: 1.08; letter-spacing: -.06em; }
h2 { font-size: 1rem; margin: 0 0 10px; }
p { margin: 0; }
.context, .scope, .muted, footer { color: #405c4b; }
.context, .mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.context { font-size: .82rem; }
.scope { max-width: 860px; }
.facts { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 24px 0; }
.fact { padding: 13px 15px; background: #f9fcf7; border: 1px solid #c9d8c9; border-radius: 6px; }
.fact small { display: block; color: #405c4b; }
.fact strong { display: block; margin-top: 2px; font-size: 1.05rem; }
.surface { overflow: auto; background: #f9fcf7; border: 1px solid #c9d8c9; border-radius: 6px; }
table { border-collapse: collapse; width: 100%; }
th, td { padding: 12px 15px; text-align: right; white-space: nowrap; border-bottom: 1px solid #d5e0d4; }
thead th { background: #deebdd; font-size: .83rem; color: #2f523d; }
th:first-child, td:first-child { text-align: left; }
tbody td:first-child { white-space: normal; }
tbody tr:last-child td { border-bottom: 0; }
td strong { font-weight: 700; }
td small { display: block; color: #405c4b; }
.notes { display: grid; gap: 10px; padding: 16px; font-size: .88rem; }
footer { margin-top: 18px; font-size: .82rem; }
@media (max-width: 760px) {
  .bar, main { width: calc(100% - 28px); }
  .bar { flex-wrap: wrap; gap: 8px; padding: 12px 0; }
  main { padding-top: 24px; }
  .facts { grid-template-columns: 1fr 1fr; }
}
"""


def _ms(value) -> str:
    if value is None:
        return "—"
    precision = 6 if value < 100_000 else 3
    return f"{value / 1_000_000:,.{precision}f}"


def _rate(value) -> str:
    return "—" if value is None else f"{value:,.1f}"


def _table(headers: list[str], rows: list[str]) -> str:
    headings = "".join(f'<th scope="col">{escape(label)}</th>' for label in headers)
    return f'<div class="surface"><table><thead><tr>{headings}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def _overview(report: dict) -> str:
    rows = []
    for row in report["results"]:
        latency = "".join(f'<td class="mono">{_ms(row["latency_ns"][key])}</td>' for key in ("p50", "p95", "p99"))
        rows.append(
            f'<tr><td><strong>{escape(row["name"])}</strong><small>{escape(row["boundary"])}</small></td>'
            f'{latency}<td class="mono">{_rate(row["work_units_per_second"])}'
            f'<small>{escape(row["work_unit"])} / s</small></td></tr>'
        )
    return _table(["Measured path", "p50 · ms", "p95 · ms", "p99 · ms", "Throughput"], rows)


def _rounds(report: dict) -> str:
    rows = []
    for row in report["results"]:
        values = "".join(f'<td class="mono">{_ms(group["latency_ns"]["p50"])}</td>' for group in row["rounds"])
        band = row["round_p50_range_ns"]
        span = "—" if band is None else f"{_ms(band[0])}–{_ms(band[1])}"
        rows.append(f'<tr><td><strong>{escape(row["name"])}</strong></td>{values}<td class="mono">{span}</td></tr>')
    rounds = [f"Round {index + 1}" for index in range(report["workload"]["rounds"])]
    return _table(["Median latency · ms", *rounds, "p50 range · ms"], rows)


def _page(report: dict, repeatability: bool) -> str:
    machine, workload = report["machine"], report["workload"]
    title = "Run-to-run repeatability" if repeatability else "Local performance baseline"
    subtitle = (
        "Each round shows the median of its measured calls. Workload order rotates between rounds."
        if repeatability else
        "Serial measurements on a synthetic single-symbol BTC workload. Latencies are pooled across successful samples."
    )
    facts = [
        ("Machine", f'{machine["cpu"]} · {machine["logical_cpus"]} logical CPUs'),
        ("Workload", f'{workload["recording_records"]:,} records · {workload["risk_losses"]:,} losses'),
        ("Sampling", f'{workload["rounds"]} rounds × {workload["samples_per_round"]} samples per path'),
        ("Correctness", f'{report["failures"]} failed checks'),
    ]
    cards = "".join(f'<div class="fact"><small>{escape(label)}</small><strong>{escape(value)}</strong></div>'
                    for label, value in facts)
    table = _rounds(report) if repeatability else _overview(report)
    before = report["load_average_before"]
    load = f"{before[0]:.2f}" if before is not None else "unavailable"
    memory = machine["memory_bytes"]
    ram = f"{memory / 2**30:.0f} GiB RAM" if memory else "RAM unreported"
    revision = machine["revision"][:7] if machine["revision"] else "unreported"
    environment = f'{machine["os"]} {machine["os_release"]} · {machine["architecture"]} · {ram}'
    nav = (
        '<a href="overview.html">Latency &amp; throughput</a><a href="rounds.html" aria-current="page">Repeatability</a>'
        if repeatability else
        '<a href="overview.html" aria-current="page">Latency &amp; throughput</a><a href="rounds.html">Repeatability</a>'
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:,"><title>{title} · QuantRisk</title><style>{CSS}</style></head>
<body><header><div class="bar"><span class="brand">QuantRisk Engine</span><nav aria-label="Results">{nav}</nav></div></header>
<main><p class="context">QR-006 · {escape(report["started_at_utc"])} · commit {escape(revision)}</p>
<h1>{title}</h1><p class="scope">{subtitle}</p>
<section class="facts" aria-label="Benchmark configuration">{cards}</section>
{table}
<div class="notes">
  <p>{workload["warmup_per_round"]} warm-up calls per path and round · nearest-rank percentiles · one request at a time</p>
  <p class="muted">{escape(environment)} · Python {escape(machine["python"])} · SQLite {escape(machine["sqlite"])} · initial 1-minute load {load}</p>
</div>
<footer>Local baseline. The HTTP measurement ends when the response body has been read.</footer></main></body></html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for file, repeatability in (("overview.html", False), ("rounds.html", True)):
        (args.output_dir / file).write_text(_page(report, repeatability), encoding="utf-8")


if __name__ == "__main__":
    main()
