from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from financial_brain.forward_edge.index_option_monitor import (
    IndexOptionMonitorError,
    OptionExitPolicy,
    evaluate_option_exit,
    execute_index_option_exit,
    index_option_protective_exit_handler,
    monitor_index_option_event,
    monitor_open_index_option_event,
    open_index_option_policies,
)
from financial_brain.forward_edge.market_events import EventKind, MarketEvent

IST = ZoneInfo("Asia/Kolkata")
SESSION_DAY = date(2026, 11, 25)
INSTRUMENT = "NFO:NIFTY26DEC26000CE"
POSITION_ID = "option-entry-decision"


def policy(**changes: Any) -> OptionExitPolicy:
    values: dict[str, Any] = {
        "position_id": POSITION_ID, "instrument_id": INSTRUMENT,
        "underlying_index_id": "NIFTY_50", "expiry": date(2026, 12, 31),
        "quantity": 50, "lot_size": 25, "quantity_unit": "OPTION_CONTRACTS",
        "time_exit_at": datetime(2026, 11, 25, 15, 0, tzinfo=IST),
        "max_quote_age_ms": 2000, "stop_bid": Decimal("70"), "target_bid": Decimal("150"),
    }
    return OptionExitPolicy(**(values | changes))


def quote(*, event_id: str = "option-tick", instrument: str = INSTRUMENT,
          bid: float = 80.0, ask: float = 81.0, available_at: datetime | None = None,
          source: str = "kite") -> MarketEvent:
    available_at = available_at or datetime(2026, 11, 25, 10, 0, tzinfo=IST)
    return MarketEvent(
        event_id=event_id, kind=EventKind.QUOTE, venue="NFO", instrument_id=instrument,
        event_time=available_at - timedelta(milliseconds=50),
        received_at=available_at, available_at=available_at,
        source_at=available_at - timedelta(milliseconds=50), source=source,
        payload={"bid": bid, "ask": ask, "bid_quantity": 100, "ask_quantity": 100,
                 "volume": 500, "depth": {"buy": [[bid, 100]], "sell": [[ask, 100]]}},
    )


@pytest.mark.parametrize(("changes", "evaluated_at", "bid", "expected"), [
    ({}, datetime(2026, 11, 25, 10, 1, tzinfo=IST), 69.0, "STOP"),
    ({}, datetime(2026, 11, 25, 10, 1, tzinfo=IST), 151.0, "TAKE_PROFIT"),
    ({}, datetime(2026, 11, 25, 15, 1, tzinfo=IST), 80.0, "TIME"),
    ({"expiry": date(2026, 11, 25),
      "time_exit_at": datetime(2026, 11, 25, 15, 25, tzinfo=IST)},
     datetime(2026, 11, 25, 15, 1, tzinfo=IST), 80.0, "EXPIRY"),
])
def test_option_exit_uses_observed_bid_for_stop_target_time_and_expiry(changes, evaluated_at, bid, expected):
    result = evaluate_option_exit(
        policy(**changes),
        quote(bid=bid, ask=bid + 1, available_at=evaluated_at - timedelta(seconds=1)),
        evaluated_at=evaluated_at,
    )
    assert (result.status, result.reason) == ("EXIT", expected)
    assert result.bid == Decimal(str(bid))
    assert result.position_quantity == 50
    assert len(result.evidence_sha256) == 64


def test_missing_stale_replay_and_post_expiry_quotes_are_unpriced_not_fills():
    now = datetime(2026, 11, 25, 10, 0, tzinfo=IST)
    missing = evaluate_option_exit(policy(), None, evaluated_at=now)
    stale = evaluate_option_exit(
        policy(), quote(available_at=now - timedelta(seconds=5)), evaluated_at=now)
    replay = evaluate_option_exit(policy(), quote(source="historical-replay"), evaluated_at=now)
    expired = evaluate_option_exit(
        policy(), quote(available_at=datetime(2027, 1, 1, 10, 0, tzinfo=IST)),
        evaluated_at=datetime(2027, 1, 1, 10, 0, tzinfo=IST))
    assert [result.status for result in (missing, stale, replay, expired)] == ["UNPRICED"] * 4
    assert all(result.bid is None for result in (missing, stale, replay, expired))


def test_unrelated_market_events_are_ignored_and_invalidation_needs_bound_evidence():
    now = datetime(2026, 11, 25, 10, 1, tzinfo=IST)
    unrelated = evaluate_option_exit(
        policy(), quote(instrument="NFO:OTHER", available_at=now - timedelta(seconds=1)), evaluated_at=now)
    assert unrelated.status == "IGNORED"
    invalidated = evaluate_option_exit(
        policy(), quote(available_at=now - timedelta(seconds=1)), evaluated_at=now,
        invalidation_reason="opposite forecast",
        invalidation_evidence_sha256="a" * 64)
    assert (invalidated.status, invalidated.reason) == ("EXIT", "INVALIDATION")
    with pytest.raises(IndexOptionMonitorError, match="evidence SHA-256"):
        evaluate_option_exit(policy(), quote(available_at=now - timedelta(seconds=1)), evaluated_at=now,
                             invalidation_reason="new signal")


class _MonitorRunner:
    def __init__(self, exit_policy: OptionExitPolicy, event: MarketEvent) -> None:
        self.event = event
        self.samples: list[dict[str, Any]] = []
        self.exposures: list[dict[str, Any]] = []
        self.resolutions: list[dict[str, Any]] = []
        self.heartbeats: list[dict[str, Any]] = []
        self.data = {
            "decisions": [{"decision_id": exit_policy.position_id, "outcome": "TRADE", "payload": {
                "candidate_intent": {"intent_id": "entry-order", "symbol": INSTRUMENT},
                "option_exit_policy": exit_policy.as_dict(),
                "option_exit_policy_sha256": exit_policy.sha256,
            }}],
            "intents": [{"order_id": "entry-order", "decision_id": exit_policy.position_id}],
            "execution_receipts": [{"order_id": "entry-order", "side": "BUY",
                                     "quantity_unit": "OPTION_CONTRACTS", "filled_quantity": 50,
                                     "requested_quantity": 50}],
            "accounting": {"positions": {INSTRUMENT: 50}},
            "unresolved_exposures": [],
        }

    def records(self, _session_id: str) -> dict[str, Any]:
        return self.data

    def source_event(self, _session_id: str, event_id: str):
        assert event_id == self.event.event_id
        return self.event, self.event.sha256()

    def record_position_monitor_sample(self, **kwargs: Any) -> bool:
        self.samples.append(kwargs)
        return True

    def record_component_heartbeat(self, **kwargs: Any) -> bool:
        self.heartbeats.append(kwargs)
        return True

    def record_unresolved_exposure(self, **kwargs: Any) -> str:
        self.exposures.append(kwargs)
        return "exposure-1"

    def resolve_unresolved_exposure(self, **kwargs: Any) -> str:
        self.resolutions.append(kwargs)
        return "resolution-1"


def test_monitor_rebuilds_position_policy_and_persists_exit_on_intraday_quote():
    frozen = policy()
    event = quote(bid=69, ask=70, event_id="stop-quote")
    runner = _MonitorRunner(frozen, event)
    assert open_index_option_policies(runner, session_id="s") == (frozen,)  # type: ignore[arg-type]
    [result] = monitor_open_index_option_event(
        runner, session_id="s", event=event,
        evaluated_at=datetime(2026, 11, 25, 10, 0, 1, tzinfo=IST),
    )  # type: ignore[arg-type]
    assert (result.status, result.reason, result.position_quantity) == ("EXIT", "STOP", 50)
    assert runner.samples[0]["record"]["bid"] == Decimal("69")
    assert runner.samples[0]["record"]["stop_price"] == Decimal("70")
    assert runner.heartbeats[0]["last_good_event_id"] == "stop-quote"


def test_runner_protective_callback_monitors_every_quote_independently_of_bar_forecasts():
    frozen = policy()
    event = quote(bid=69, ask=70, event_id="between-forecast-stop")
    runner = _MonitorRunner(frozen, event)
    callback = index_option_protective_exit_handler(session_id="s")
    callback(event, runner)  # type: ignore[arg-type]
    assert runner.samples[0]["record"]["event_id"] == event.event_id
    assert runner.samples[0]["record"]["reason"] == "STOP"


def test_missing_mark_is_durable_unresolved_and_fresh_quote_resolves_it():
    frozen = policy()
    event = quote(event_id="fresh-quote")
    runner = _MonitorRunner(frozen, event)
    missing = monitor_index_option_event(
        runner, session_id="s", policy=frozen, event=None,
        evaluated_at=datetime(2026, 11, 25, 10, 0, tzinfo=IST),
    )  # type: ignore[arg-type]
    assert (missing.status, missing.reason) == ("UNPRICED", "MISSING_OPTION_QUOTE")
    assert len(runner.exposures) == 1
    runner.data["unresolved_exposures"] = [{"exposure_id": "exposure-1",
                                            "exposure_key": f"index-option:{frozen.position_id}"}]
    marked = monitor_index_option_event(
        runner, session_id="s", policy=frozen, event=event,
        evaluated_at=datetime(2026, 11, 25, 10, 0, 1, tzinfo=IST),
    )  # type: ignore[arg-type]
    assert marked.status == "HOLD"
    assert runner.resolutions[0]["resolution"] == "FRESH_MARK"


def test_open_policy_is_not_reissued_while_close_order_is_unreconciled():
    frozen = policy()
    runner = _MonitorRunner(frozen, quote())
    runner.data["decisions"].append({"decision_id": "close-1", "outcome": "CLOSE_POSITION",
                                     "payload": {"adapter": "index-option-position-v1",
                                                 "position_id": frozen.position_id}})
    runner.data["intents"].append({"order_id": "close-order-1", "decision_id": "close-1"})
    runner.data["accounting"]["oms_order_states"] = {"close-order-1": "UNKNOWN"}
    assert open_index_option_policies(runner, session_id="s") == ()  # type: ignore[arg-type]


class _ExitRunner:
    def __init__(self, policy_value: OptionExitPolicy, event: MarketEvent, *, allowed: bool = True) -> None:
        self.policy_value, self.event, self.allowed = policy_value, event, allowed
        self.decisions: list[dict[str, Any]] = []
        self.executions: list[dict[str, Any]] = []
        self.risk_records: list[dict[str, Any]] = []

    def records(self, _session_id: str) -> dict[str, Any]:
        return {"accounting": {"positions": {INSTRUMENT: 50}},
                "risk_verdicts": self.risk_records}

    def source_event(self, _session_id: str, _event_id: str):
        return self.event, self.event.sha256()

    def decide(self, **kwargs: Any) -> None:
        self.decisions.append(kwargs)

    def record_decision_manifest(self, **kwargs: Any) -> None:
        self.manifest = kwargs

    def record_risk_verdict(self, **kwargs: Any) -> None:
        self.risk_records.append(kwargs | {"decision_id": kwargs["decision_id"]})
        self.risk_records[-1]["allowed"] = self.allowed

    def execute_paper_intent(self, **kwargs: Any) -> dict[str, Any]:
        self.executions.append(kwargs)
        return {"status": "FILLED", "filled_quantity": kwargs["quantity"]}


def test_exit_decision_is_stable_risk_gated_and_routes_sell_at_observed_bid():
    frozen = policy()
    event = quote(event_id="trigger-quote", bid=69, ask=70)
    evaluation = evaluate_option_exit(
        frozen, event, evaluated_at=datetime(2026, 11, 25, 10, 0, 1, tzinfo=IST))
    decision_id = f"index-option-exit:{frozen.position_id}:s:{event.event_id}"
    runner = _ExitRunner(frozen, event)
    result = execute_index_option_exit(
        runner, session_id="s", policy=frozen, evaluation=evaluation,
        manifest={"decision_id": decision_id},
        risk={"allowed": True, "policy_id": "exit-risk-v1", "policy_sha256": "b" * 64},
        execution={"event_id": event.event_id, "limit_price": Decimal("69"),
                   "tick_size": Decimal("0.05"), "freeze_limit": 100,
                   "slice_size": 25, "adverse_slippage_bps": Decimal("0"), "latency_ms": 100},
    )  # type: ignore[arg-type]
    assert result.decision_id == decision_id
    assert runner.decisions[0]["outcome"] == "CLOSE_POSITION"
    assert runner.decisions[0]["payload"]["quantity_unit"] == "OPTION_CONTRACTS"
    assert runner.executions[0]["side"] == "SELL"
    assert runner.executions[0]["quantity"] == 50
    assert runner.executions[0]["limit_price"] == Decimal("69")


def test_denied_option_exit_risk_verdict_records_decision_without_order():
    frozen = policy()
    event = quote(event_id="trigger-quote", bid=69, ask=70)
    evaluation = evaluate_option_exit(
        frozen, event, evaluated_at=datetime(2026, 11, 25, 10, 0, 1, tzinfo=IST))
    decision_id = f"index-option-exit:{frozen.position_id}:s:{event.event_id}"
    runner = _ExitRunner(frozen, event, allowed=False)
    result = execute_index_option_exit(
        runner, session_id="s", policy=frozen, evaluation=evaluation,
        manifest={"decision_id": decision_id},
        risk={"allowed": True, "policy_id": "exit-risk-v1", "policy_sha256": "b" * 64},
        execution={"event_id": event.event_id, "limit_price": Decimal("69"),
                   "tick_size": Decimal("0.05"), "freeze_limit": 100,
                   "slice_size": 25, "adverse_slippage_bps": Decimal("0"), "latency_ms": 100},
    )  # type: ignore[arg-type]
    assert result.receipt is None
    assert runner.decisions and runner.risk_records[0]["allowed"] is False
    assert runner.executions == []
