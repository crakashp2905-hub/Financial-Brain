"""Run a discovery/validation grid, then test at most one frozen Four-Node candidate.

The 2024+ TEST period is not opened during the 128-variant discovery/validation pass. The
discovery family receives Holm correction. A single candidate is selected only when it has
positive discovery and validation net returns and Holm-adjusted discovery p <= 0.05. If no
candidate qualifies, the test period is not evaluated. A qualifying candidate is the only
variant whose test-period strategy outcomes are calculated and written.

The committed historical 2024+ results were exposed for all variants and remain contaminated;
this runner change does not restore or certify that holdout. Inputs must be authorized, frozen,
and independently checked before a new study is started.
"""
from __future__ import annotations

import json
import math
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from financial_brain.costs.india import CostModel, Segment
from financial_brain.strategies.four_node.backtest import (
    BARS, all_variants, events_for, outcome, takes, variant_code,
)

PERIODS = (("DISCOVERY", "2016-01-01", "2021-12-31"),
           ("VALIDATION", "2022-01-01", "2023-12-31"),
           ("TEST", "2024-01-01", "2099-12-31"))
RESEARCH_PERIODS = ("DISCOVERY", "VALIDATION")
RT = CostModel().round_trip(turnover=1_000_000, segment=Segment.INTRADAY, bucket="mega")["bps"] / 1e4


def _period(day: str) -> str:
    for name, start, end in PERIODS:
        if start <= day <= end:
            return name
    return "NONE"


def _outcome_config(variant: dict[str, str]) -> tuple[int, int]:
    n4 = 0 if variant["N4_DEFINITION"] == "NEXT_OPPOSITE_FRACTAL" else 1
    significant = 0 if variant["SIGNIFICANT_CANDLE"] == "BOTH_WICKS_GT_BODY" else 1
    return n4, significant


def run_one(path: str, *, periods: tuple[str, ...] = RESEARCH_PERIODS,
            variants: list[dict[str, str]] | None = None
            ) -> dict[str, list[tuple[str, str, float, float, int, int]]]:
    """Evaluate requested variants only over requested periods for one instrument file."""
    valid_periods = {name for name, _, _ in PERIODS}
    if not periods or len(set(periods)) != len(periods) or not set(periods) <= valid_periods:
        raise ValueError("periods must be a non-empty unique subset of DISCOVERY/VALIDATION/TEST")
    selected = all_variants() if variants is None else variants
    if not selected:
        raise ValueError("at least one variant is required")
    with np.load(path, allow_pickle=False) as z:
        days = [str(d) for d in z["days"]]
        o, h, lo, c = (z[key] for key in ("o", "h", "l", "c"))
        if any(a >= b for a, b in zip(days, days[1:])):
            raise ValueError("session dates must be strictly increasing")
        if "TEST" not in periods:
            eligible = [i for i, day in enumerate(days) if _period(day) in periods]
            if not eligible:
                return {variant_code(v): [] for v in selected}
            # Do not pass holdout bars to event generation during discovery/validation.
            end = max(eligible) + 1
            days, o, h, lo, c = days[:end], o[:end], h[:end], lo[:end], c[:end]
        configs = {_outcome_config(v) for v in selected}
        evs = events_for(o, h, lo, c, RT, days=days, outcome_configs=configs)
    sym = Path(path).stem
    out: dict[str, list[tuple[str, str, float, float, int, int]]] = {
        variant_code(v): [] for v in selected
    }
    last_exit_bar: dict[str, dict[int, int]] = {variant_code(v): {} for v in selected}
    for ev in evs:
        day = days[ev.day]
        if _period(day) not in periods:
            continue
        for variant in selected:
            code = variant_code(variant)
            if not takes(ev, variant):
                continue
            entry_bar = ev.bar + 1
            if entry_bar >= BARS or entry_bar <= last_exit_bar[code].get(ev.day, -1):
                continue
            net_return, r_multiple, exit_bar = outcome(ev, variant)
            out[code].append((sym, day, net_return, r_multiple, entry_bar, exit_bar))
            last_exit_bar[code][ev.day] = exit_bar
    return out


def _run_one_task(task: tuple[str, tuple[str, ...], list[dict[str, str]]]
                  ) -> dict[str, list[tuple[str, str, float, float, int, int]]]:
    path, periods, variants = task
    return run_one(path, periods=periods, variants=variants)


def stats(rows: list[tuple[str, str, float, float, int, int]]) -> dict[str, int | float]:
    n = len(rows)
    if n < 2:
        return {"n": n}
    x = np.array([r[2] for r in rows])
    rr = np.array([r[3] for r in rows])
    m, s = float(x.mean()), float(x.std(ddof=1))
    t = m / (s / math.sqrt(n)) if s > 0 else 0.0
    p = 0.5 * math.erfc(t / math.sqrt(2))       # one-sided, H1: mean > 0
    return {"n": n, "mean_net_bps": m * 1e4, "t": t, "p_one_sided": p, "win": float((x > 0).mean()),
            "mean_R": float(rr.mean()), "total_net": float(x.sum())}


def select_test_candidate(table: list[dict[str, Any]]) -> str | None:
    """Select at most one frozen candidate using discovery significance and validation sign."""
    eligible = [row for row in table
                if row["DISCOVERY"].get("mean_net_bps", 0) > 0
                and row["DISCOVERY"].get("p_holm", 1) <= 0.05
                and row["VALIDATION"].get("mean_net_bps", 0) > 0]
    if not eligible:
        return None
    eligible.sort(key=lambda row: (-row["DISCOVERY"].get("t", float("-inf")), row["code"]))
    return str(eligible[0]["code"])


def main(src: Path, dst: Path, limit: int | None) -> None:
    if not src.is_dir():
        raise FileNotFoundError(f"NPZ source directory does not exist: {src}")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    files = sorted(str(p) for p in src.glob("*.npz"))[:limit]
    if not files:
        raise ValueError(f"no minute-bar NPZ inputs found in {src}")
    variants = {variant_code(v): v for v in all_variants()}
    merged: dict[str, list[tuple[str, str, float, float, int, int]]] = {code: [] for code in variants}
    tasks = [(path, RESEARCH_PERIODS, list(variants.values())) for path in files]
    with ProcessPoolExecutor(max_workers=7) as ex:
        for i, part in enumerate(ex.map(_run_one_task, tasks, chunksize=1)):
            for code, rows in part.items():
                merged[code].extend(rows)
            print(f"research {i + 1}/{len(files)}", flush=True)

    table: list[dict[str, Any]] = []
    for code, variant in variants.items():
        by_period = {name: [row for row in merged[code] if _period(row[1]) == name]
                     for name in RESEARCH_PERIODS}
        table.append({"code": code, "choices": variant,
                      **{name: stats(by_period[name]) for name in by_period}})

    # Correct the complete frozen discovery family before candidate selection.
    p_values = sorted((float(row["DISCOVERY"].get("p_one_sided", 1.0)), row["code"])
                      for row in table)
    running, adjusted = 0.0, {}
    for i, (p_value, code) in enumerate(p_values):
        running = max(running, min(1.0, (len(p_values) - i) * p_value))
        adjusted[code] = running
    for row in table:
        row["DISCOVERY"]["p_holm"] = adjusted[row["code"]]

    selected_code = select_test_candidate(table)
    if selected_code is not None:
        selected_variant = variants[selected_code]
        test_tasks = [(path, ("TEST",), [selected_variant]) for path in files]
        test_rows: list[tuple[str, str, float, float, int, int]] = []
        with ProcessPoolExecutor(max_workers=7) as ex:
            for i, part in enumerate(ex.map(_run_one_task, test_tasks, chunksize=1)):
                test_rows.extend(part.get(selected_code, []))
                print(f"test {i + 1}/{len(files)} (single frozen candidate)", flush=True)
        next(row for row in table if row["code"] == selected_code)["TEST"] = stats(test_rows)

    table.sort(key=lambda row: (-row["DISCOVERY"].get("t", -99), row["code"]))
    dst.mkdir(parents=True, exist_ok=True)
    artifact = {
        "protocol": {
            "test_period": "2024-01-01 onward",
            "test_gate": "positive discovery net bps, Holm-adjusted discovery p <= 0.05, and positive validation net bps",
            "selected_test_variant": selected_code,
            "test_period_variant_count": int(selected_code is not None),
            "holdout_access": "Discovery/validation pass truncates input before 2024; test outcomes are computed only for the single selected variant; no candidate means no test pass.",
            "inference_note": "The one-sided normal approximation is exploratory; independent data, preregistration, dependence-aware inference, and cost validation remain required.",
        },
        "round_trip_cost": RT,
        "files": len(files),
        "periods": PERIODS,
        "variants": table,
    }
    (dst / "grid.json").write_text(json.dumps(artifact, indent=1))
    print("written", dst / "grid.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("npz_dir", type=Path, help="authorized source directory of minute OHLC arrays")
    parser.add_argument("out_dir", type=Path, help="destination for the research result JSON")
    parser.add_argument("--limit", type=int, help="limit input files for a smoke run")
    args = parser.parse_args()
    main(args.npz_dir, args.out_dir, args.limit)
