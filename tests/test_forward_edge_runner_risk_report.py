from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from financial_brain.forward_edge.trader_dashboard import (
    DESKS, DeskDashboardSnapshot, build_trader_dashboard, render_trader_dashboard,
)
from financial_brain.forward_edge.session_runner import ForwardSessionRunner, ForwardSessionRunnerError
from financial_brain.forward_edge.session_state import ForwardRunConfig, SessionState
from financial_brain.forward_edge.session_state import ForwardSessionStore
from financial_brain.forward_edge.session_ops import REQUIRED_PREFLIGHT
from financial_brain.learning.risk_distribution import (
    build_distributional_path_targets, chronological_block_cvar_with_uncertainty,
    portfolio_episodes_from_risk_report,
)
from financial_brain.learning.quantile_critic import (
    fit_chronological_quantile_critic, quantile_training_rows_from_risk_report,
)
from financial_brain.learning.temporal_risk_state import (
    temporal_risk_policy_state_before, temporal_risk_state_from_risk_report,
)
from financial_brain.learning.episode_terminal import (
    TerminalReason, resolve_episode_boundary_from_runner_report, terminal_episode_return_target,
)
from financial_brain.learning.stress_scenarios import (
    StressScenarioError, build_stress_scenario_family,
    historical_stress_blocks_from_risk_report,
)


class _FakeStore:
    def __init__(self, configs: dict[str, ForwardRunConfig]) -> None:
        self.configs = configs

    def session_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self.configs))

    def config(self, session_id: str) -> ForwardRunConfig:
        return self.configs[session_id]

    def state(self, session_id: str) -> SessionState:
        return SessionState.CLOSED


class _RunnerHarness:
    build_long_horizon_risk_report_from_ledger = (
        ForwardSessionRunner.build_long_horizon_risk_report_from_ledger
    )
    _sha256 = staticmethod(ForwardSessionRunner._sha256)

    def __init__(self, configs: dict[str, ForwardRunConfig], reports: dict[str, dict]) -> None:
        self.state_store = _FakeStore(configs)
        self._reports = reports

    def records(self, session_id: str) -> dict:
        report = self._reports[session_id]
        reconciliation = report["day_end_reconciliation"]
        return {
            "session_reports": [report],
            "accounting": {
                "status": "RECONCILED_NET", "cash_reconciled": True, "errors": [],
                "unresolved_order_ids": [], "filled_order_count": 1, "positions": {},
                "charges_inr": "0", "cash_inr": reconciliation["cash_inr"],
            },
        }


def _history(count: int = 8) -> tuple[_RunnerHarness, tuple[date, ...], dict, dict]:
    expected = tuple(date(2026, 1, 5) + timedelta(days=index) for index in range(count))
    configs = {}
    reports = {}
    benchmark = {}
    cash = {}
    for index, session in enumerate(expected):
        session_id = f"paper-{index}"
        configs[session_id] = ForwardRunConfig(
            exchange_date=session, cohort="paper", strategy_sha256="a" * 64,
            benchmark="NIFTY50", instrument_universe=("NSE:ABC",),
            capital=Decimal("100000"), constraints={}, ledger_id="ledger",
        )
        reconciled_at = datetime.combine(session, datetime.min.time(), timezone.utc) + timedelta(hours=11)
        reconciliation = {
            "schema": "fb.forward-day-end-reconciliation.v1",
            "session_id": session_id,
            "exchange_date": session.isoformat(),
            "reconciled_at_utc": reconciled_at.isoformat(),
            "cash_inr": str(100_000 * (1 + .001 * index)),
            "charges_inr": "0",
            "positions": {},
            "marked_equity_inr": str(100_000 * (1 + .001 * index)),
            "reconciled": True,
            "profitability_eligible": True,
            "cash_reconciled": True,
            "fees_reconciled": True,
            "inventory_reconciled": True,
            "fixture_gross_only": False,
        }
        reconciliation["reconciliation_sha256"] = _RunnerHarness._sha256(reconciliation)
        close_body = {
            "session_id": session_id,
            "status": "CLOSED",
            "closed_at": reconciled_at.isoformat(),
            "day_end_reconciliation": reconciliation,
        }
        reports[session_id] = close_body | {"report_sha256": _RunnerHarness._sha256(close_body)}
        available_at = (reconciled_at - timedelta(minutes=1)).isoformat()
        benchmark[session.isoformat()] = {
            "return": .002, "source_id": f"kite-benchmark-{session}",
            "source_sha256": f"{index + 1:064x}", "available_at_utc": available_at,
        }
        cash[session.isoformat()] = {
            "return": .0001, "source_id": f"cash-rate-{session}",
            "source_sha256": f"{index + 101:064x}", "available_at_utc": available_at,
        }
    return _RunnerHarness(configs, reports), expected, benchmark, cash


def test_runner_builds_long_horizon_risk_from_reconciled_paper_ledger_and_point_in_time_inputs():
    runner, expected, benchmark, cash = _history()
    report = runner.build_long_horizon_risk_report_from_ledger(
        ledger_id="ledger", benchmark_id="NIFTY50", expected_sessions=expected,
        benchmark_returns=benchmark, cash_returns=cash, rolling_window_sessions=5,
        ruin_horizon_sessions=8, minimum_history_sessions=5, bootstrap_paths=20, block_size=2,
    )

    assert report["evidence_status"] == "SUFFICIENT"
    assert report["sessions"] == len(expected)
    assert report["input_evidence"][0]["source_ids"]["paper_session_report"] == "paper-0"
    assert report["input_evidence"][0]["source_sha256"]["benchmark_return"] == "0" * 63 + "1"
    assert report["input_evidence"][0]["cash_weight_basis"] == (
        "MEAN_OPEN_CLOSE_RECONCILED_CASH_TO_EQUITY"
    )
    assert report["cash_drag_inr"] > 0


def test_runner_refuses_missing_session_or_return_coverage():
    runner, expected, benchmark, cash = _history()
    partial_expected = expected[:4] + expected[5:]
    partial_dates = {value.isoformat() for value in partial_expected}
    with pytest.raises(ForwardSessionRunnerError, match="exactly one runner session"):
        runner.build_long_horizon_risk_report_from_ledger(
            ledger_id="ledger", benchmark_id="NIFTY50", expected_sessions=partial_expected,
            benchmark_returns={key: value for key, value in benchmark.items() if key in partial_dates},
            cash_returns={key: value for key, value in cash.items() if key in partial_dates},
        )
    with pytest.raises(ForwardSessionRunnerError, match="cover exactly every expected session"):
        runner.build_long_horizon_risk_report_from_ledger(
            ledger_id="ledger", benchmark_id="NIFTY50", expected_sessions=expected,
            benchmark_returns={key: value for key, value in benchmark.items() if key != expected[-1].isoformat()},
            cash_returns=cash,
        )


def test_runner_refuses_future_return_evidence_and_corrupt_paper_report():
    runner, expected, benchmark, cash = _history()
    benchmark[expected[0].isoformat()]["available_at_utc"] = (
        datetime(2026, 1, 6, tzinfo=timezone.utc).isoformat()
    )
    with pytest.raises(ForwardSessionRunnerError, match="unavailable at the paper session close"):
        runner.build_long_horizon_risk_report_from_ledger(
            ledger_id="ledger", benchmark_id="NIFTY50", expected_sessions=expected,
            benchmark_returns=benchmark, cash_returns=cash,
        )


def test_real_forward_runner_cash_sessions_flow_into_auditable_long_horizon_report(tmp_path: Path):
    state = ForwardSessionStore(tmp_path / "state.sqlite")
    runner = ForwardSessionRunner(state, tmp_path / "journal.sqlite")
    # Thirty five reconciled sessions exceed the dependence-aware estimator's
    # minimum history, so this covers the paper-ledger-to-CVaR path end to end.
    expected = tuple(date(2026, 1, 5) + timedelta(days=index) for index in range(35))
    for index, session in enumerate(expected):
        session_id = f"cash-day-{index}"
        config = ForwardRunConfig(
            exchange_date=session, cohort="paper", strategy_sha256="a" * 64,
            benchmark="NIFTY50", instrument_universe=("NSE:ABC",),
            capital=Decimal("100000"), constraints={}, ledger_id="cash-ledger",
        )
        opened_at = datetime.combine(session, datetime.min.time(), timezone.utc) + timedelta(hours=9)
        closed_at = opened_at + timedelta(hours=7)
        runner.begin(session_id, config, now=opened_at,
                     preflight={key: True for key in REQUIRED_PREFLIGHT})
        close = runner.close_session(session_id, complete=True, now=closed_at)
        assert close["status"] == "CLOSED"
        if index == 0:
            boundary = resolve_episode_boundary_from_runner_report(
                close, starting_equity=100_000, scheduled_end=True,
            )
            assert boundary.reason is TerminalReason.SCHEDULED_END
            assert terminal_episode_return_target(boundary) == 0
    def evidence(prefix: str, rate: float) -> dict[str, dict[str, object]]:
        return {
            session.isoformat(): {
                "return": rate,
                "source_id": f"{prefix}-{session.isoformat()}",
                "source_sha256": f"{index + (1 if prefix == 'benchmark' else 101):064x}",
                "available_at_utc": (
                    datetime.combine(session, datetime.min.time(), timezone.utc)
                    + timedelta(hours=15, minutes=59)
                ).isoformat(),
            }
            for index, session in enumerate(expected)
        }

    report = runner.build_long_horizon_risk_report_from_ledger(
        ledger_id="cash-ledger", benchmark_id="NIFTY50", expected_sessions=expected,
        benchmark_returns=evidence("benchmark", .002), cash_returns=evidence("cash", .0001),
        rolling_window_sessions=2, ruin_horizon_sessions=3, minimum_history_sessions=2,
        bootstrap_paths=20, block_size=2,
    )
    episodes = portfolio_episodes_from_risk_report(report)
    cvar = chronological_block_cvar_with_uncertainty(
        episodes, tail_probability=0.1, bootstrap_samples=200, block_size=5, seed=7,
    )
    temporal_state = temporal_risk_state_from_risk_report(
        report, risk_budget_fraction_of_peak=.05,
    )
    policy_state = temporal_risk_policy_state_before(
        "market-regime-1", temporal_state, decision_date=expected[-1] + timedelta(days=1),
    )
    margin_evidence = {
        session.isoformat(): {
            "fraction": 0.0, "source_id": f"margin-snapshot-{index}",
            "source_sha256": f"{index + 501:064x}",
            "available_at_utc": (
                datetime.combine(session, datetime.min.time(), timezone.utc)
                + timedelta(hours=15, minutes=59)
            ).isoformat(),
        }
        for index, session in enumerate(expected)
    }
    historical_blocks = historical_stress_blocks_from_risk_report(
        report, margin_evidence=margin_evidence, block_length=10,
    )
    stress_family = build_stress_scenario_family(blocks=historical_blocks, version="runner-history-v1")
    targets = build_distributional_path_targets(
        episodes, horizons_sessions=(1, 2), minimum_paths=2,
    )
    training_rows = quantile_training_rows_from_risk_report(report, lookback_sessions=1)
    critic, validation = fit_chronological_quantile_critic(
        training_rows, validation_start=training_rows[2].session_date or date.max,
        minimum_validation_rows=2, quantile_levels=(.1, .5, .9), steps=10, bounds=(-.1, .1),
    )
    assert report["evidence_status"] == "SUFFICIENT"
    assert report["input_evidence"][0]["source_ids"]["paper_session_report"] == "cash-day-0"
    assert report["observed_max_drawdown"] == 0
    assert report["cash_drag_inr"] > 0
    assert targets["episode_count"] == 35
    assert targets["horizons"][0]["evidence_status"] == "SUFFICIENT"
    assert cvar.episode_count == 35 and cvar.tail_episode_count == 4
    assert cvar.lower_cvar_loss <= cvar.cvar_loss <= cvar.upper_cvar_loss
    assert cvar.method == "circular_moving_block:5"
    assert temporal_state.observations[-1].session_date == expected[-1]
    assert '"observation_date":"2026-02-08"' in policy_state
    assert '"remaining_risk_budget_amount"' in policy_state
    assert len(historical_blocks) == 26
    assert len(stress_family.scenarios) == 130
    late_margin = dict(margin_evidence)
    late_margin[expected[-1].isoformat()] = {
        **late_margin[expected[-1].isoformat()],
        "available_at_utc": datetime(2026, 2, 8, 17, tzinfo=timezone.utc).isoformat(),
    }
    with pytest.raises(StressScenarioError, match="unavailable at session close"):
        historical_stress_blocks_from_risk_report(
            report, margin_evidence=late_margin, block_length=10,
        )
    assert critic.research_only and critic.promotion_authorized is False
    assert validation["training_rows"] == 2
    assert validation["validation_rows"] == len(training_rows) - 2
    snapshots = tuple(DeskDashboardSnapshot(
        desk=desk, as_of=datetime(2026, 1, 9, 16, tzinfo=timezone.utc), source_mode="PAPER",
        source_sha256=f"{index + 1:064x}", newest_quote_age_seconds=1.0,
        maximum_quote_age_seconds=10.0, risk_policy_status="PASS", holdings=(),
        free_cash_inr=100_000.0, daily_net_pnl_inr=0.0, historical_net_pnl_inr=0.0,
    ) for index, desk in enumerate(sorted(DESKS)))
    dashboard = build_trader_dashboard(snapshots=snapshots, long_horizon_risk=report)
    page = render_trader_dashboard(dashboard, tmp_path / "risk-report.html").read_text(encoding="utf-8")
    assert "Long-horizon portfolio risk" in page
    assert report["report_sha256"] in page
    runner.close()

    runner, expected, benchmark, cash = _history()
    runner._reports["paper-0"]["day_end_reconciliation"]["cash_inr"] = "1"
    with pytest.raises(ForwardSessionRunnerError, match="close report is invalid"):
        runner.build_long_horizon_risk_report_from_ledger(
            ledger_id="ledger", benchmark_id="NIFTY50", expected_sessions=expected,
            benchmark_returns=benchmark, cash_returns=cash,
        )
