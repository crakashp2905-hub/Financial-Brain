# Feature inference latency and memory benchmark v1

The benchmark harness runs the repository's `StreamingOHLCVAggregator` with five
Indian-index identifiers and 100 liquid-stock placeholders over 375 one-minute
observations per instrument. It exercises all six configured horizons (1m, 5m, 15m,
30m, 1h and 1d), builds 52,080 bars from 39,375 input observations, and records three
untraced wall-clock runs plus one separate Python-allocation-traced memory run.

The captured 2026-11-29 Windows 11 / Python 3.13.5 result was:

- Median full-session aggregation: **11.238 seconds**.
- P95 of the three measured runs: **11.251 seconds** (the maximum of only three samples;
  this is a smoke benchmark, not a production latency SLO).
- Throughput at median: **3,504 input events/second**.
- Peak `tracemalloc` allocation: **57,687,945 bytes** (about 55.0 MiB).

The exact environment and per-run observations are in
`docs/edge-program/SL-02-17-feature-inference-benchmark-2026-11-29.json`.

## Limits

The workload uses deterministic generated OHLCV and placeholder instruments, not actual
Kite market captures or the complete production feature stack. The memory figure covers
Python-traced allocations, not RSS/native allocations. Feature calculation overhead,
network/provider latency, storage, other feature families, market bursts and longer
multi-session runs are not included. The results cannot set production SLOs or capacity
limits; calibrated acceptance targets and authorized captured-market fixtures remain
open.
