from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from financial_brain.evaluation.matched_baselines import (
    MatchedBaselineError, compare_baseline_alpha_by_context, compare_matched_baselines,
)


def _manifest() -> dict[str, str]:
    return {
        "universe_id": "fixture-nse-liquid",
        "period_start": "2024-01-01",
        "period_end": "2024-12-31",
        "capital_basis_inr": 1_000_000.0,
        "return_basis": "FIXED_CAPITAL_BPS",
        "dataset_sha256": "a" * 64,
        "candidate_sha256": "b" * 64,
        "cost_schedule_sha256": "c" * 64,
        "protocol_sha256": "d" * 64,
    }


def _rows(n: int = 40) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    arms = {
        "FOUR_NODE": (3.0, 60_000_000.0, 1),
        "N2_BREAKOUT": (1.0, 60_000_000.0, 1),
        "OPENING_RANGE": (2.0, 45_000_000.0, 1),
        "RANDOM_MATCHED": (0.5, 61_000_000.0, 1),
        "NO_TRADE": (0.0, 0.0, 0),
    }
    for i in range(n):
        session = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
        for arm, (ret, exposure, trades) in arms.items():
            value = 0.0 if arm == "NO_TRADE" else ret + i % 3
            rows.append({"session_id": session, "arm": arm, "net_return_bps": value,
                         "gross_exposure_inr_minutes": exposure, "trade_count": trades})
    return rows


def _run(rows=None):
    return compare_matched_baselines(manifest=_manifest(), rows=_rows() if rows is None else rows,
                                     bootstrap_draws=1000, block_length=5, seed=9)


def test_report_compares_all_controls_with_reproducible_familywise_block_intervals():
    first, second = _run(), _run()
    assert first == second == _run(list(reversed(_rows())))
    assert first["paired_sessions"] == 40
    assert set(first["comparisons"]) == {
        "N2_BREAKOUT", "OPENING_RANGE", "RANDOM_MATCHED", "NO_TRADE",
    }
    assert first["comparisons"]["N2_BREAKOUT"]["mean_incremental_net_bps_per_session"] == 2.0
    assert first["comparisons"]["NO_TRADE"]["baseline_mean_net_bps_per_session"] == 0.0
    assert first["method"]["promotional_or_profitability_claim"] is False
    assert len(first["input_rows_sha256"]) == 64
    digest = first.pop("report_sha256")
    assert digest == hashlib.sha256(
        json.dumps(first, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def test_report_rejects_missing_arm_and_unmatched_random_exposure():
    rows = [row for row in _rows() if not (row["session_id"] == "2024-01-01"
                                           and row["arm"] == "N2_BREAKOUT")]
    with pytest.raises(MatchedBaselineError, match="all arms"):
        _run(rows)

    rows = _rows()
    random_row = next(row for row in rows if row["session_id"] == "2024-01-01"
                      and row["arm"] == "RANDOM_MATCHED")
    random_row["gross_exposure_inr_minutes"] = 20.0
    with pytest.raises(MatchedBaselineError, match="unmatched"):
        _run(rows)


def test_report_rejects_invalid_cohorts_and_synthetic_no_trade_profit():
    manifest = _manifest()
    manifest["dataset_sha256"] = "not-a-hash"
    with pytest.raises(MatchedBaselineError, match="dataset_sha256"):
        compare_matched_baselines(manifest=manifest, rows=_rows(), bootstrap_draws=1000)

    rows = _rows()
    no_trade = next(row for row in rows if row["arm"] == "NO_TRADE")
    no_trade["net_return_bps"] = 0.01
    with pytest.raises(MatchedBaselineError, match="NO_TRADE"):
        _run(rows)


def test_report_rejects_short_period_for_dependence_robust_inference():
    with pytest.raises(MatchedBaselineError, match="too few paired sessions"):
        _run(_rows(19))


def test_cli_writes_a_hashed_exploratory_report_without_overwriting_input(tmp_path):
    input_path, output_path = tmp_path / "frozen-input.json", tmp_path / "report.json"
    payload = {"schema": "fb.matched_baseline_input.v1", "manifest": _manifest(), "rows": _rows(20)}
    input_path.write_text(json.dumps(payload), encoding="utf-8")
    original_input = input_path.read_bytes()
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/research/compare_matched_baselines.py",
         str(input_path), str(output_path)], cwd=root, check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert input_path.read_bytes() == original_input
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["schema"] == "fb.matched_baseline_report.v1"
    assert report["paired_sessions"] == 20
    assert "exploratory only" in result.stdout


def test_stratified_alpha_report_covers_all_required_context_dimensions():
    rows = []
    for i in range(40):
        session = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
        context = {"asset_class": "EQUITY" if i % 2 else "ETF",
                   "horizon": "INTRADAY" if i % 2 else "SWING",
                   "regime": "HIGH_VOL" if i % 2 else "LOW_VOL",
                   "cost_bucket": "HIGH" if i % 2 else "LOW",
                   "exposure_bucket": "LARGE" if i % 2 else "SMALL",
                   "signal_availability": "AVAILABLE" if i % 2 else "MISSING"}
        for arm, net in (("CANDIDATE", 4.0 + i % 3), ("CASH", 1.0 + i % 3)):
            rows.append({"session_id": session, "arm": arm, "net_return_bps": net,
                         "gross_exposure_inr_minutes": 10_000.0, "trade_count": 1,
                         **context})
    report = compare_baseline_alpha_by_context(
        manifest=_manifest(), rows=rows, candidate_arm="CANDIDATE", baseline_arm="CASH",
        block_length=5, bootstrap_draws=1000, seed=11,
    )
    assert set(report["comparisons"]) == {
        "asset_class", "horizon", "regime", "cost_bucket", "exposure_bucket", "signal_availability",
    }
    assert all(result["mean_incremental_net_bps_per_session"] == 3.0
               for levels in report["comparisons"].values() for result in levels.values())
    assert report["method"]["profitability_claim"] is False
    assert len(report["report_sha256"]) == 64


def test_stratified_alpha_report_requires_common_context_per_session():
    rows = []
    for i in range(40):
        session = (date(2024, 1, 1) + timedelta(days=i)).isoformat()
        common = {"horizon": "DAY", "regime": "NORMAL", "cost_bucket": "LOW",
                  "exposure_bucket": "SMALL", "signal_availability": "AVAILABLE"}
        rows.append({"session_id": session, "arm": "CANDIDATE", "net_return_bps": 2.0,
                     "gross_exposure_inr_minutes": 5_000.0, "trade_count": 1,
                     "asset_class": "EQUITY", **common})
        rows.append({"session_id": session, "arm": "CASH", "net_return_bps": 0.0,
                     "gross_exposure_inr_minutes": 0.0, "trade_count": 0,
                     "asset_class": "ETF", **common})
    with pytest.raises(MatchedBaselineError, match="not matched"):
        compare_baseline_alpha_by_context(manifest=_manifest(), rows=rows,
                                          candidate_arm="CANDIDATE", baseline_arm="CASH",
                                          bootstrap_draws=1000)
