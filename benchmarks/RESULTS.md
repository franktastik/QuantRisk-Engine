# QR-006 local benchmark

The loopback dashboard request took **16.304 ms at p50** and **16.664 ms at p99** on the measured workload. All 3,030 timed calls and 300 warm-up calls passed their correctness checks.

[Latency and throughput screenshot](../screenshots/benchmark-latency.png) · [Five-round repeatability screenshot](../screenshots/benchmark-repeatability.png) · [Raw JSON samples](evidence/qr-006-local.json)

## Measured results

| Workload | p50 | p95 | p99 | Timed throughput |
| --- | ---: | ---: | ---: | ---: |
| SQLite ingestion | 32.216 ms | 34.890 ms | 41.658 ms | 90,392 records/s |
| Per-mark valuation | 3.417 µs | 3.500 µs | 3.667 µs | 291,924 valuations/s |
| Full SQLite replay | 14.734 ms | 14.881 ms | 14.956 ms | 203,498 records/s |
| Historical VaR/ES | 0.932 ms | 0.945 ms | 0.950 ms | 4,393,908 loss observations/s |
| Normal VaR/ES | 1.621 ms | 1.654 ms | 1.692 ms | 2,523,007 loss observations/s |
| Dashboard HTTP request | 16.304 ms | 16.509 ms | 16.664 ms | 61.3 requests/s |

Five rounds each used 10 warm-ups and 101 timed calls per workload. The dashboard's per-round p50 ranged from 16.189 to 16.367 ms. Percentiles use nearest rank over the 505 successful timed samples per workload. Throughput divides completed work by the sum of its timed durations.

The run used an Apple M5 with 10 logical CPUs and 16 GiB RAM, Darwin 25.6.0 on arm64, Python 3.12.16, and SQLite 3.54.1. The input was a 487,119-byte synthetic BTC recording with 3,000 records and a separate seeded sample of 4,096 losses at 99% confidence. HTTP ran over loopback with one request at a time.

Each import used a freshly initialized SQLite database and committed one batch. Readback and correctness checks ran outside the timer. Full replay used a preloaded database and evaluated its latest mark. The HTTP timer included server processing and reading the response body. Browser rendering and the separate metrics request were outside the timed interval.

## Reproduce

```bash
python -m pip install -e '.[service]'
python benchmarks/run.py --http --records 3000 --losses 4096 \
  --rounds 5 --warmup 10 --samples 101 --output /tmp/quantrisk-benchmark.json
python benchmarks/render.py /tmp/quantrisk-benchmark.json --output-dir /tmp/quantrisk-report
```

Open `overview.html` and `rounds.html` in the report directory. The checked-in sample was measured at commit `2404e92`.

A separate profiler run found that ingestion spent most of its time decoding and re-encoding NDJSON, while replay spent most of its time decoding and validating events. Loss validation was prominent in both tail estimates, and the normal estimate also spent time computing sample standard deviation. The figures above come from the unprofiled run.

A Terraform/ECS trial is deferred. This baseline describes a serial synthetic workload on one machine. A cloud capacity decision would need representative recording sizes, a concurrency target, and cost and teardown criteria.
