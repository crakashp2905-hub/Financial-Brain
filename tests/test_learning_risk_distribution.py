import hashlib
import json
import pytest
from datetime import date, datetime, timedelta, timezone

from financial_brain.learning.risk_distribution import (
    DistributionalRiskError,
    episode_cvar_with_uncertainty,
    ChronologicalPortfolioEpisode,
    chronological_block_cvar_with_uncertainty,
    quantile_bellman_targets,
    quantile_huber_loss,
    build_distributional_path_targets,
    portfolio_episodes_from_risk_report,
)


def test_quantile_bellman_targets_preserve_distribution_and_clip_bounds():
    assert quantile_bellman_targets(1.0, (-2.0, 0.0, 3.0), gamma=0.5, bounds=(-1, 2)) == (0.0, 1.0, 2)


def test_terminal_quantile_target_does_not_bootstrap():
    assert quantile_bellman_targets(-2.0, (), gamma=0.9, terminal=True) == (-2.0,)
    with pytest.raises(DistributionalRiskError, match="terminal"):
        quantile_bellman_targets(-2.0, (1.0,), gamma=0.9, terminal=True)


def test_quantile_target_rejects_invalid_numeric_input():
    with pytest.raises(DistributionalRiskError):
        quantile_bellman_targets(0.0, (float("nan"),), gamma=0.9)


def test_quantile_huber_loss_is_finite_and_zero_at_matching_target():
    assert quantile_huber_loss((1.0,), (1.0,), quantile_levels=(0.5,)) == 0.0
    assert quantile_huber_loss((0.0,), (-2.0, 2.0), quantile_levels=(0.5,)) > 0


def test_episode_cvar_reports_deterministic_uncertainty_interval():
    returns = tuple([0.01] * 38 + [-0.10, -0.20])
    first = episode_cvar_with_uncertainty(returns, bootstrap_samples=500, seed=11)
    second = episode_cvar_with_uncertainty(returns, bootstrap_samples=500, seed=11)
    assert first == second
    assert first.episode_count == 40
    assert first.tail_episode_count == 2
    assert first.cvar_loss == pytest.approx(0.15)
    assert first.lower_cvar_loss <= first.cvar_loss <= first.upper_cvar_loss


def test_episode_cvar_refuses_thin_tail_and_nonfinite_returns():
    with pytest.raises(DistributionalRiskError, match="20 episodes"):
        episode_cvar_with_uncertainty((0.0,) * 19)
    with pytest.raises(DistributionalRiskError, match="finite"):
        episode_cvar_with_uncertainty((0.0,) * 19 + (float("inf"),))


def test_chronological_block_cvar_is_seeded_and_preserves_tail_estimate():
    episodes = tuple(
        ChronologicalPortfolioEpisode(date(2020, 1, 1) + timedelta(days=index),
                                      0.01 if index % 7 else -0.08,
                                      "HIGH_VOL" if index % 7 == 0 else "NORMAL")
        for index in range(70)
    )
    first = chronological_block_cvar_with_uncertainty(episodes, block_size=5,
                                                      bootstrap_samples=300, seed=9)
    second = chronological_block_cvar_with_uncertainty(episodes, block_size=5,
                                                       bootstrap_samples=300, seed=9)
    assert first == second
    assert first.method == "circular_moving_block:5"
    assert first.episode_count == 70 and first.tail_episode_count == 4
    assert first.cvar_loss > 0
    assert first.lower_cvar_loss <= first.cvar_loss <= first.upper_cvar_loss


def test_chronological_block_cvar_rejects_unordered_or_thin_sessions():
    episodes = tuple(ChronologicalPortfolioEpisode(date(2020, 1, 1) + timedelta(days=index),
                                                   0.0, "NORMAL") for index in range(30))
    with pytest.raises(DistributionalRiskError, match="chronological"):
        chronological_block_cvar_with_uncertainty((episodes[1], episodes[0], *episodes[2:]))
    with pytest.raises(DistributionalRiskError, match="30 episodes"):
        chronological_block_cvar_with_uncertainty(episodes[:20])


def test_paper_risk_report_generates_hash_bound_quantile_downside_and_catastrophic_path_targets():
    evidence = [{
        "session": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
        "net_return": -0.25 if index in {12, 30} else 0.005,
        "source_ids": {"paper_session_report": f"paper-{index}",
                       "benchmark_return": f"benchmark-{index}", "cash_return": f"cash-{index}"},
        "source_sha256": {"paper_session_report": f"{index + 1:064x}",
                           "benchmark_return": f"{index + 101:064x}", "cash_return": f"{index + 201:064x}"},
        "source_available_at_utc": {
            name: (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=index)).isoformat()
            for name in ("paper_session_report", "benchmark_return", "cash_return")
        },
    } for index in range(45)]
    report = {"schema": "fb.long_horizon_portfolio_risk.v1", "sessions": len(evidence),
              "input_evidence": evidence}
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    episodes = portfolio_episodes_from_risk_report(report)
    targets = build_distributional_path_targets(
        episodes, horizons_sessions=(1, 5, 10), minimum_paths=20,
        catastrophic_loss_fraction=0.20,
    )

    assert targets["episode_count"] == 45
    one_day, five_day, ten_day = targets["horizons"]
    assert one_day["catastrophic_path_count"] == 2
    assert five_day["catastrophic_path_count"] >= 2
    assert ten_day["evidence_status"] == "SUFFICIENT"
    assert ten_day["downside_cvar_loss_fraction"] > 0
    assert len(one_day["catastrophic_paths"][0]["input_source_sha256"]) == 1
    assert len(targets["report_sha256"]) == 64


def test_distributional_path_targets_reject_unbound_and_tampered_history():
    episodes = tuple(ChronologicalPortfolioEpisode(
        date(2026, 1, 1) + timedelta(days=index), -0.01, "UNKNOWN", f"{index + 1:064x}"
    ) for index in range(5))
    with pytest.raises(DistributionalRiskError, match="covered by episode history"):
        build_distributional_path_targets(episodes, horizons_sessions=(10,))
    with pytest.raises(DistributionalRiskError, match="hash-bound"):
        build_distributional_path_targets((ChronologicalPortfolioEpisode(
            date(2026, 1, 1), -0.01, "UNKNOWN"),), horizons_sessions=(1,))

    report = {"schema": "fb.long_horizon_portfolio_risk.v1", "sessions": 1,
              "input_evidence": [{"session": "2026-01-01", "net_return": -0.01,
                                  "source_ids": {"paper_session_report": "s"},
                                  "source_sha256": {"paper_session_report": "a" * 64},
                                  "source_available_at_utc": {
                                      "paper_session_report": "2026-01-01T00:00:00Z"}}],
              "report_sha256": "0" * 64}
    with pytest.raises(DistributionalRiskError, match="digest"):
        portfolio_episodes_from_risk_report(report)
