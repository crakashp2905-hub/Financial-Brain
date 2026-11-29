"""Reproducible synthetic latency/memory benchmark for streaming feature bars."""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
import tracemalloc
from datetime import datetime, timedelta
from math import ceil
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_brain.features.streaming_bars import (
    DEFAULT_INTERVALS,
    MinuteOHLCV,
    StreamingOHLCVAggregator,
)

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
SESSION_CLOSE = datetime(2026, 11, 27, 15, 30, tzinfo=IST)
INDEX_IDS = ("NSE:NIFTY50", "NSE:NIFTYBANK", "NSE:NIFTYFIN", "NSE:NIFTYMIDCAP",
             "BSE:SENSEX")


def _universe(instrument_count: int) -> tuple[str, ...]:
    if type(instrument_count) is not int or instrument_count < len(INDEX_IDS):
        raise ValueError(f"instrument_count must be at least {len(INDEX_IDS)}")
    stocks = tuple(f"NSE:LIQUID{i:03d}" for i in range(instrument_count - len(INDEX_IDS)))
    return (*INDEX_IDS, *stocks)


def _run_once(instruments: tuple[str, ...], minute_count: int) -> tuple[float, int, int]:
    aggregator = StreamingOHLCVAggregator(
        instruments=instruments, session_open=SESSION_OPEN, session_close=SESSION_CLOSE,
        intervals=DEFAULT_INTERVALS,
    )
    started = time.perf_counter()
    for minute in range(minute_count):
        timestamp = SESSION_OPEN + timedelta(minutes=minute)
        for ordinal, instrument_id in enumerate(instruments):
            base = 100.0 + ordinal * 5.0
            close = base + minute * 0.01 + (minute % 7) * 0.001
            aggregator.add(MinuteOHLCV(
                instrument_id=instrument_id, timestamp=timestamp,
                available_at=timestamp + timedelta(seconds=1),
                open=close - 0.005, high=close + 0.02, low=close - 0.02,
                close=close, volume=100.0 + minute,
                source_event_id=f"synthetic:{instrument_id}:{minute:03d}",
            ))
    cutoff = min(SESSION_OPEN + timedelta(minutes=minute_count), SESSION_CLOSE)
    bars = aggregator.advance(cutoff)
    elapsed = time.perf_counter() - started
    return elapsed, len(bars), minute_count * len(instruments)


def _percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, ceil(quantile * len(ordered)) - 1)]


def run_benchmark(*, instrument_count: int = 105, minute_count: int = 375,
                  warmups: int = 1, repeats: int = 5) -> dict[str, Any]:
    if type(minute_count) is not int or not 1 <= minute_count <= 375:
        raise ValueError("minute_count must be between 1 and 375")
    if type(repeats) is not int or repeats < 1 or type(warmups) is not int or warmups < 0:
        raise ValueError("repeats must be positive and warmups non-negative integers")
    instruments = _universe(instrument_count)
    for _ in range(warmups):
        _run_once(instruments, minute_count)

    elapsed_seconds: list[float] = []
    bar_count = 0
    event_count = 0
    for _ in range(repeats):
        elapsed, bar_count, event_count = _run_once(instruments, minute_count)
        elapsed_seconds.append(elapsed)
    median = statistics.median(elapsed_seconds)
    tracemalloc.start()
    _, memory_bar_count, memory_event_count = _run_once(instruments, minute_count)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    if (memory_bar_count, memory_event_count) != (bar_count, event_count):
        raise RuntimeError("timed and memory-traced benchmark workload diverged")
    return {
        "schema": "fb.feature-inference-benchmark.v1",
        "measurement_type": "SYNTHETIC_DETERMINISTIC_MICROBENCHMARK",
        "feature_path": "financial_brain.features.streaming_bars.StreamingOHLCVAggregator",
        "dataset": {
            "source": "generated synthetic minute OHLCV; no observed market data",
            "session_date": SESSION_OPEN.date().isoformat(),
            "instruments": list(instruments), "instrument_count": len(instruments),
            "index_count": min(len(instruments), len(INDEX_IDS)),
            "liquid_stock_placeholder_count": max(0, len(instruments) - len(INDEX_IDS)),
            "minutes_per_instrument": minute_count,
            "input_event_count": event_count,
            "intervals": list(DEFAULT_INTERVALS), "emitted_bar_count": bar_count,
        },
        "execution": {"warmups": warmups, "repeats": repeats,
                      "elapsed_seconds_by_repeat": elapsed_seconds,
                      "median_elapsed_seconds": median,
                      "p95_elapsed_seconds": _percentile(elapsed_seconds, 0.95),
                      "events_per_second_at_median": event_count / median if median else None,
                      "latency_measurement_tracemalloc_enabled": False,
                      "peak_traced_memory_bytes": peak,
                      "memory_measurement_runs": 1},
        "environment": {"python": platform.python_version(), "platform": platform.platform(),
                        "processor": platform.processor() or "UNREPORTED",
                        "logical_cpu_count": os.cpu_count()},
        "limitations": [
            "Synthetic prices and volume are a repeatable workload proxy, not Kite observations or production coverage.",
            "tracemalloc reports Python-traced allocations, not total process RSS or native-library memory.",
            "One host and one execution path do not establish production latency SLOs or universal capacity.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instruments", type=int, default=105)
    parser.add_argument("--minutes", type=int, default=375)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run_benchmark(instrument_count=args.instruments, minute_count=args.minutes,
                           warmups=args.warmups, repeats=args.repeats)
    rendered = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"wrote {args.output}")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
