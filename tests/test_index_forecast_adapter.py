from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pytest

from financial_brain.forecasting.index_journal import ForecastIssue, append_issue, connect
from financial_brain.forward_edge.index_forecast_adapter import (
    IndexForecastRouteError,
    execute_index_forecast_candidate,
)
from financial_brain.forward_edge.index_option_monitor import OptionExitPolicy
from financial_brain.forward_edge.index_portfolio_guard import seal_index_portfolio_risk_evidence
from financial_brain.forward_edge.index_signal_lifecycle import reconcile_index_forecast_signal
from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.strategy_adapter import CandidateSignal
from financial_brain.kernel.registry import StrategyEligibility, StrategySpec
from financial_brain.learning.risk_model_guard import RiskModelEvidence, evaluate_risk_model_guard

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 11, 25)
END = datetime(2026, 11, 25, 9, 30, tzinfo=IST)
INSTRUMENT = "NFO:NIFTY26DEC26000CE"
SNAPSHOT_SHA = "d" * 64
MODEL_SHA = "a" * 64
RISK_KEYS = ["BETA:NIFTY", "INDEX:NIFTY_50", "SECTOR:FINANCIALS"]


def _cross_asset_policy() -> dict[str, Any]:
    return {
        "schema": "fb.index-cross-asset-risk-policy.v1", "policy_id": "index-risk-v1",
        "max_age_ms": 5000, "max_total_gross_inr": "1000000",
        "max_unresolved_gross_inr": "1000", "required_keys": RISK_KEYS,
        "limits_inr": {key: {"max_abs_net_inr": "50000", "max_gross_inr": "75000"}
                        for key in RISK_KEYS},
    }


def _cross_asset_evidence(*, candidate_net: str = "5000", candidate_gross: str = "5000") -> dict[str, Any]:
    net = lambda value: {key: value for key in RISK_KEYS}
    return seal_index_portfolio_risk_evidence({
        "schema": "fb.index-cross-asset-risk-evidence.v1",
        "as_of_utc": (END + timedelta(seconds=4)).isoformat(),
        "observed_at_utc": (END + timedelta(seconds=5)).isoformat(),
        "received_at_utc": (END + timedelta(seconds=5, milliseconds=100)).isoformat(),
        "available_at_utc": (END + timedelta(seconds=6)).isoformat(),
        "current_net_exposures_inr": net("0"), "current_gross_exposures_inr": net("0"),
        "candidate_net_exposures_inr": net(candidate_net),
        "candidate_gross_exposures_inr": net(candidate_gross),
        "current_total_gross_inr": "0", "candidate_total_gross_inr": "15000",
        "unresolved_gross_inr": "0", "portfolio_snapshot_sha256": "7" * 64,
        "candidate_risk_source_sha256": "8" * 64,
        "source_refs": ["canonical-paper-snapshot", "option-greek-and-issuer-lookthrough"],
    })


def _spec() -> StrategySpec:
    return StrategySpec(
        "nifty-15m-options", "v1", {"threshold": 0.65}, "owner",
        family="index_forecast_options", code_sha256="b" * 64,
        asset_scope=("NFO_OPTIONS",), decision_clock="completed_15m_bar",
        direction="LONG", stop_exit="risk_policy", horizon="intraday",
        data_requirements=("index_15m", "option_quote"),
    )


class _Runner:
    def __init__(self, *, mutate_event: str | None = None) -> None:
        eligibility = StrategyEligibility(
            "nifty-15m-options", "v1", "PAPER_ELIGIBLE", "frozen/nifty-options.json",
            "c" * 64, "approved for paper only", _spec().hash(),
        )
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.lifecycle_records: list[dict[str, Any]] = []
        self.state_store = SimpleNamespace(config=lambda _session: SimpleNamespace(
            mode="LIVE_PAPER", exchange_date=DAY,
            constraints={"strategy_eligibilities": [asdict(eligibility)],
                         "index_cross_asset_risk_policy": _cross_asset_policy()},
        ))
        event_hash = "e" * 64 if mutate_event == "hash" else SNAPSHOT_SHA
        instrument = "NFO:OTHER" if mutate_event == "instrument" else INSTRUMENT
        source = "kite" if mutate_event != "source" else "fixture-replay"
        ask_quantity = 99 if mutate_event == "depth" else 100
        self.event = MarketEvent(
            event_id="option-observed", kind=EventKind.QUOTE, venue="NFO",
            instrument_id=instrument, event_time=END + timedelta(seconds=4),
            received_at=END + timedelta(seconds=5), available_at=END + timedelta(seconds=5),
            source=source, source_at=END + timedelta(seconds=4),
            payload={"bid": 99.0, "ask": 101.0, "bid_quantity": 100,
                     "ask_quantity": ask_quantity, "source_snapshot_sha256": event_hash},
        )

    def source_event(self, _session: str, _event_id: str) -> tuple[MarketEvent, str]:
        return self.event, "f" * 64

    def decide(self, **kwargs: Any) -> None:
        self.calls.append(("decide", kwargs))

    def record_decision_manifest(self, **kwargs: Any) -> None:
        self.calls.append(("manifest", kwargs))

    def record_risk_verdict(self, **kwargs: Any) -> None:
        self.calls.append(("risk", kwargs))

    def execute_paper_intent(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("execute", kwargs))
        return {"status": "FILLED", "order_id": kwargs["order_id"], "filled_quantity": 25}

    def records(self, _session_id: str) -> dict[str, Any]:
        return {"decisions": [], "intents": [], "execution_receipts": [],
                "accounting": {"positions": {}, "oms_order_states": {}}, "events": []}

    def record_index_signal_lifecycle(self, **kwargs: Any) -> bool:
        self.lifecycle_records.append(kwargs)
        return True


def _fixture(tmp_path, *, eligible: bool = True, observation_tier: str = "LIVE_OBSERVED",
             issue_status: Literal["ISSUED", "ABSTAINED", "MISSED"] = "ISSUED",
             mutate_event: str | None = None,
             probabilities: dict[str, float] | None = None):
    journal = connect(tmp_path / "forecast.sqlite")
    snapshot = {
        "status": "OBSERVED", "source_snapshot_sha256": SNAPSHOT_SHA,
        "observed_at": (END + timedelta(seconds=4)).isoformat(),
        "available_at": (END + timedelta(seconds=5)).isoformat(),
        "bid": 99.0, "ask": 101.0, "bid_depth": 100, "ask_depth": 100,
        "instrument_id": INSTRUMENT, "underlying_index_id": "NIFTY_50",
        "exchange": "NFO", "source_id": "kite", "symbol": "NIFTY26DEC26000CE", "token": "12345",
        "expiry": "2026-12-31", "strike": "26000", "option_type": "CE",
        "lot_size": 25, "quote_event_id": "option-observed",
        "observation_tier": observation_tier,
    }
    issue = ForecastIssue(
        session_date=DAY, interval_end=END, decision_at=END + timedelta(seconds=5),
        issued_at=END + timedelta(seconds=6), model_sha256=MODEL_SHA,
        feature_manifest_sha256="1" * 64, index_id="NIFTY_50", bar_cutoff_at=END,
        data_source_at=END, strategy_config_sha256="2" * 64,
        option_quote_snapshot=snapshot, expected_cost_bps=12.5,
        paper_eligible=eligible,
        paper_eligibility_reason=None if eligible else "not approved",
        status=issue_status,
        probabilities=probabilities or {"UP": 0.7, "DOWN": 0.1, "FLAT": 0.2},
        source_observed_at=END + timedelta(seconds=4),
        source_available_at=END + timedelta(seconds=5), max_quote_age_ms=5000,
        abstention_or_miss_reason="forecast abstained" if issue_status == "ABSTAINED" else None,
    )
    receipt = append_issue(journal, issue)
    return journal, receipt["forecast_id"], _Runner(mutate_event=mutate_event)


def _route(runner: _Runner, journal, forecast_id: str,
           *, predicted_cost_fraction: str = "0.00125", decision_id: str | None = None,
           cross_evidence: dict[str, Any] | None = None):
    decision_at = END + timedelta(seconds=7)
    spec = _spec()
    eligibility = StrategyEligibility(
        "nifty-15m-options", "v1", "PAPER_ELIGIBLE", "frozen/nifty-options.json",
        "c" * 64, "approved for paper only", spec.hash(),
    )
    risk_evidence = RiskModelEvidence(True, 100, 100, 80, 0.4, 0.8, 0.02, 0.01, 0.08)
    decision_id = decision_id or f"index-option:{forecast_id}:{INSTRUMENT}"
    exit_policy = OptionExitPolicy(
        position_id=decision_id, instrument_id=INSTRUMENT, underlying_index_id="NIFTY_50",
        expiry=date(2026, 12, 31), quantity=25, lot_size=25, quantity_unit="OPTION_CONTRACTS",
        time_exit_at=datetime(2026, 11, 25, 15, 20, tzinfo=IST), max_quote_age_ms=1500,
        stop_bid=Decimal("70"), target_bid=Decimal("150"),
    )
    manifest: dict[str, Any] = {
        "decision_id": decision_id, "decision_at_utc": decision_at.isoformat(),
        "selections": [{"symbol": INSTRUMENT, "quantity": 25}],
        "sources": [{"source_id": f"index-forecast:{forecast_id}", "sha256": "PLACEHOLDER"}],
        "model_sha256": "6" * 64,
        "predicted_return_fraction": "0.00325", "predicted_cost_fraction": predicted_cost_fraction,
        "cost_model_sha256": "3" * 64,
        "forecast": {"p10_fraction": "-0.001", "p50_fraction": "0.003",
                     "p90_fraction": "0.006", "probability_exceeds_cost": "0.7"},
        "feature_ids": ["index.direction"], "feature_schema_sha256": "4" * 64,
        "expected_tail_loss_fraction": "0.02", "tail_loss_uncertainty_fraction": "0.01",
        "risk_budget_fraction": "0.08",
        "tail_risk_evidence_sha256": evaluate_risk_model_guard(risk_evidence).evidence_sha256,
    }
    signal = CandidateSignal(
        "nifty-15m-options", "v1", INSTRUMENT, "BUY", 25, decision_id,
        decision_at.isoformat(), Decimal("101"),
        {"feature_ids": ["index.direction"], "feature_schema_sha256": "4" * 64,
         "forecast_id": forecast_id, "forecast_payload_sha256": "PLACEHOLDER",
         "forecast_model_sha256": MODEL_SHA, "option_exit_policy": exit_policy.as_dict()},
        quantity_unit="OPTION_CONTRACTS",
    )
    # The hash and source binding are read from the canonical journal row just as the adapter does.
    row = journal.execute("SELECT payload_sha256 FROM forecast_issues WHERE issue_id=?", [forecast_id]).fetchone()
    digest = str(row[0])
    manifest["sources"][0]["sha256"] = digest
    signal.signal_payload["forecast_payload_sha256"] = digest
    return execute_index_forecast_candidate(
        runner,  # type: ignore[arg-type]
        forecast_journal=journal, forecast_id=forecast_id, session_id="session-1",
        spec=spec, eligibility=eligibility, signal=signal,
        input_event_ids=("option-observed",), manifest=manifest,
        risk={"allowed": True, "risk_model_evidence": risk_evidence,
              "policy_id": "risk-v1", "policy_sha256": "5" * 64,
              "cross_asset_exposure_evidence": (cross_evidence if cross_evidence is not None
                                                 else _cross_asset_evidence())},
        execution={"event_id": "option-fill-quote", "limit_price": Decimal("101"),
                   "tick_size": Decimal("0.05"), "freeze_limit": 100,
                   "slice_size": 25, "adverse_slippage_bps": Decimal("5"), "latency_ms": 100},
    )


def test_verified_forecast_routes_exact_option_through_canonical_paper_pipeline(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        result = _route(runner, journal, forecast_id)
        assert result.receipt == {"status": "FILLED", "order_id": result.intent.intent_id,
                                  "filled_quantity": 25}
        assert [name for name, _ in runner.calls] == ["decide", "manifest", "risk", "execute"]
        decision_payload = runner.calls[0][1]["payload"]
        assert decision_payload["forecast_id"] == forecast_id
        assert len(decision_payload["forecast_payload_sha256"]) == 64
        assert decision_payload["forecast_model_sha256"] == MODEL_SHA
        assert decision_payload["index_portfolio_risk"]["allowed"] is True
        assert decision_payload["index_portfolio_risk_evidence"]["evidence_sha256"] == \
            decision_payload["index_portfolio_risk"]["evidence_sha256"]
        manifest_sources = runner.calls[1][1]["manifest"]["sources"]
        assert any(row["source_id"] == f"index-cross-asset-risk:{forecast_id}"
                   for row in manifest_sources)
        assert runner.calls[-1][1]["quantity_unit"] == "OPTION_CONTRACTS"
    finally:
        journal.close()


def test_verified_forecast_lifecycle_is_persisted_to_session_audit(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        result = reconcile_index_forecast_signal(
            runner, forecast_journal=journal, forecast_id=forecast_id,
            session_id="session-1", evaluated_at=END + timedelta(seconds=7),
        )
        assert result.state == "PAPER_ELIGIBLE"
        assert len(runner.lifecycle_records) == 1
        assert runner.lifecycle_records[0]["record"]["evidence_sha256"] == result.evidence_sha256
    finally:
        journal.close()


@pytest.mark.parametrize("kwargs, message", [
    ({"eligible": False}, "paper-eligible"),
    ({"observation_tier": "REPLAY"}, "replay, fixture"),
    ({"eligible": False, "issue_status": "ABSTAINED"}, "paper-eligible"),
    ({"mutate_event": "hash"}, "does not match"),
    ({"mutate_event": "instrument"}, "does not match"),
    ({"mutate_event": "depth"}, "does not match"),
    ({"mutate_event": "source"}, "replay, fixture"),
])
def test_ineligible_or_nonmatching_forecast_never_reaches_oms(
        tmp_path, kwargs: dict[str, Any], message: str):
    journal, forecast_id, runner = _fixture(tmp_path, **kwargs)
    try:
        with pytest.raises(IndexForecastRouteError, match=message):
            _route(runner, journal, forecast_id)
        assert runner.calls == []
    finally:
        journal.close()


def test_forecast_refresh_rejects_nondeterministic_decision_id_before_pipeline(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        with pytest.raises(IndexForecastRouteError, match="deterministic forecast/contract decision ID"):
            _route(runner, journal, forecast_id, decision_id="new-id-on-refresh")
        assert runner.calls == []
    finally:
        journal.close()


def test_cross_asset_exposure_breach_becomes_a_withheld_decision_without_oms_order(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        result = _route(runner, journal, forecast_id,
                        cross_evidence=_cross_asset_evidence(candidate_net="60000",
                                                             candidate_gross="60000"))
        assert result.receipt is None
        assert [name for name, _ in runner.calls] == ["decide", "manifest", "risk"]
        assert runner.calls[0][1]["outcome"] == "WITHHELD"
        assert "NET_CAP:INDEX:NIFTY_50" in runner.calls[0][1]["reason_codes"]
        assert runner.calls[2][1]["allowed"] is False
    finally:
        journal.close()


def test_missing_cross_asset_policy_evidence_fails_before_pipeline(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        with pytest.raises(IndexForecastRouteError, match="cross-asset portfolio risk gate failed closed"):
            _route(runner, journal, forecast_id, cross_evidence={"missing": "evidence"})
        assert runner.calls == []
    finally:
        journal.close()


def test_option_candidate_requires_positive_cost_adjusted_forecast_and_frozen_costs(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        # This test deliberately exercises payload corruption detection before route validation.
        journal.execute("DROP TRIGGER forecast_issues_no_update")
        journal.execute("UPDATE forecast_issues SET payload_sha256=? WHERE issue_id=?",
                        ["0" * 64, forecast_id])
        with pytest.raises(IndexForecastRouteError, match="payload hash or identity"):
            _route(runner, journal, forecast_id)
        assert runner.calls == []
    finally:
        journal.close()


def test_flat_dominant_index_forecast_cannot_open_a_directional_option(tmp_path):
    journal, forecast_id, runner = _fixture(
        tmp_path, probabilities={"UP": 0.2, "DOWN": 0.2, "FLAT": 0.6})
    try:
        with pytest.raises(IndexForecastRouteError, match="inconsistent with issued directional forecast"):
            _route(runner, journal, forecast_id)
        assert runner.calls == []
    finally:
        journal.close()


def test_option_candidate_cannot_understate_issued_round_trip_cost(tmp_path):
    journal, forecast_id, runner = _fixture(tmp_path)
    try:
        with pytest.raises(IndexForecastRouteError, match="positive net value after exact frozen costs"):
            _route(runner, journal, forecast_id, predicted_cost_fraction="0.0005")
        assert runner.calls == []
    finally:
        journal.close()
