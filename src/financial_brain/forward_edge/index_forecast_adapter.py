"""Fail-closed bridge from the issued index forecast journal to the paper OMS.

The adapter does not infer option value from directional class probabilities. A caller must
provide a separately calibrated option-return distribution, frozen net-cost estimate, risk
evidence, and exact observed contract quote. Passing those gates routes through the existing
canonical strategy pipeline; this module never talks to a broker.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

from financial_brain.forecasting.index_journal import ForecastIssue
from financial_brain.forward_edge.market_events import EventKind
from financial_brain.forward_edge.index_option_monitor import IndexOptionMonitorError, OptionExitPolicy
from financial_brain.forward_edge.index_portfolio_guard import (
    IndexPortfolioRiskError,
    evaluate_index_portfolio_risk,
)
from financial_brain.forward_edge.strategy_adapter import CandidateSignal
from financial_brain.forward_edge.strategy_pipeline import (
    CandidateExecution,
    StrategyPipelineError,
    execute_candidate,
)
from financial_brain.kernel.registry import StrategyEligibility, StrategySpec

if TYPE_CHECKING:
    from financial_brain.forward_edge.session_runner import ForwardSessionRunner


class IndexForecastRouteError(ValueError):
    """An index forecast lacks the evidence required for a paper options route."""


_CONTRACT_FIELDS = {"instrument_id", "underlying_index_id", "exchange", "symbol", "token",
                    "source_id", "expiry", "strike", "option_type", "lot_size", "quote_event_id",
                    "observation_tier"}
IST = ZoneInfo("Asia/Kolkata")


def _time(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise IndexForecastRouteError(f"forecast {field} timestamp is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IndexForecastRouteError(f"forecast {field} timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise IndexForecastRouteError(f"forecast {field} timestamp must be timezone-aware")
    return parsed


def _verified_issue(journal: sqlite3.Connection, forecast_id: str) -> tuple[dict[str, Any], str]:
    cursor = journal.execute("SELECT * FROM forecast_issues WHERE issue_id=?", [forecast_id])
    row = cursor.fetchone()
    if row is None:
        raise IndexForecastRouteError("forecast ID is absent from the issued-forecast journal")
    names = [item[0] for item in cursor.description or ()]
    stored = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(names, row, strict=True))
    try:
        if stored["paper_eligible"] not in (0, 1):
            raise IndexForecastRouteError("forecast paper-eligibility flag is not boolean")
        snapshot = json.loads(stored["option_quote_snapshot_json"])
        probabilities = (json.loads(stored["probabilities_json"])
                         if stored["probabilities_json"] is not None else None)
        issue = ForecastIssue(
            session_date=date.fromisoformat(stored["session_date"]),
            interval_end=_time(stored["interval_end"], "interval_end"),
            decision_at=_time(stored["decision_at"], "decision_at"),
            issued_at=_time(stored["issued_at"], "issued_at"),
            model_sha256=stored["model_sha256"],
            feature_manifest_sha256=stored["feature_manifest_sha256"],
            index_id=stored["index_id"],
            bar_cutoff_at=_time(stored["bar_cutoff_at"], "bar_cutoff_at"),
            data_source_at=_time(stored["data_source_at"], "data_source_at"),
            strategy_config_sha256=stored["strategy_config_sha256"],
            option_quote_snapshot=snapshot,
            expected_cost_bps=float(stored["expected_cost_bps"]),
            paper_eligible=bool(stored["paper_eligible"]),
            paper_eligibility_reason=stored["paper_eligibility_reason"],
            status=stored["status"], probabilities=probabilities,
            source_observed_at=_time(stored["source_observed_at"], "source_observed_at")
            if stored["source_observed_at"] else None,
            source_available_at=_time(stored["source_available_at"], "source_available_at")
            if stored["source_available_at"] else None,
            max_quote_age_ms=int(stored["max_quote_age_ms"]),
            abstention_or_miss_reason=stored["abstention_or_miss_reason"],
        )
        payload = issue.normalized()
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, InvalidOperation) as exc:
        if isinstance(exc, IndexForecastRouteError):
            raise
        raise IndexForecastRouteError(f"forecast journal row cannot be verified: {exc}") from exc
    if (stored["issue_id"] != payload["forecast_id"] or
            stored["forecast_id"] != payload["forecast_id"] or
            stored["payload_sha256"] != digest):
        raise IndexForecastRouteError("forecast journal payload hash or identity does not verify")
    return payload, digest


def execute_index_forecast_candidate(
    runner: ForwardSessionRunner,
    *,
    forecast_journal: sqlite3.Connection,
    forecast_id: str,
    session_id: str,
    spec: StrategySpec,
    eligibility: StrategyEligibility,
    signal: CandidateSignal,
    input_event_ids: tuple[str, ...],
    manifest: dict[str, Any],
    risk: dict[str, Any],
    execution: dict[str, Any],
) -> CandidateExecution:
    """Verify a live, issued forecast and route its matching contract candidate to paper OMS.

    ``option_quote_snapshot`` in the forecast journal must contain a full, exact contract identity,
    the observed quote event ID and ``observation_tier=LIVE_OBSERVED``. The candidate manifest must
    carry the same forecast ID/hash/model and a positive calibrated expected net return after costs.
    """
    payload, payload_sha256 = _verified_issue(forecast_journal, forecast_id)
    try:
        config = runner.state_store.config(session_id)
    except (AttributeError, KeyError, ValueError) as exc:
        raise IndexForecastRouteError("paper session has no frozen configuration") from exc
    if getattr(config.mode, "value", config.mode) != "LIVE_PAPER":
        raise IndexForecastRouteError("forecast routing requires a LIVE_PAPER session")
    if payload["status"] != "ISSUED" or payload["paper_eligible"] is not True:
        raise IndexForecastRouteError("only an issued, explicitly paper-eligible forecast can route")
    if payload["session_date"] != config.exchange_date.isoformat():
        raise IndexForecastRouteError("forecast session date differs from the paper session")
    quote = payload["option_quote_snapshot"]
    if quote.get("status") != "OBSERVED" or quote.get("observation_tier") != "LIVE_OBSERVED":
        raise IndexForecastRouteError("replay, fixture, stale or unavailable option quotes cannot route")
    if _CONTRACT_FIELDS - quote.keys():
        raise IndexForecastRouteError("observed quote lacks exact option contract identity")
    if (quote["instrument_id"] != signal.symbol or quote["underlying_index_id"] != payload["index_id"]
            or signal.quantity_unit != "OPTION_CONTRACTS"):
        raise IndexForecastRouteError("candidate does not match the forecast's exact option contract")
    expected_decision_id = f"index-option:{forecast_id}:{signal.symbol}"
    if signal.decision_id != expected_decision_id:
        raise IndexForecastRouteError(
            "forecast refresh must reuse the deterministic forecast/contract decision ID")
    if (not isinstance(quote["exchange"], str) or not quote["exchange"].strip() or
            not isinstance(quote["source_id"], str) or not quote["source_id"].strip() or
            not isinstance(quote["symbol"], str) or not quote["symbol"].strip() or
            not isinstance(quote["option_type"], str) or quote["option_type"] not in {"CE", "PE"} or
            isinstance(quote["token"], bool) or not isinstance(quote["token"], (str, int))
            or not str(quote["token"]).strip() or not isinstance(quote["lot_size"], int)
            or isinstance(quote["lot_size"], bool) or quote["lot_size"] < 1
            or signal.quantity % quote["lot_size"] != 0 or
            f"{quote['exchange']}:{quote['symbol']}" != signal.symbol):
        raise IndexForecastRouteError("option right, token or lot quantity is invalid")
    try:
        expiry = date.fromisoformat(str(quote["expiry"]))
        strike = Decimal(str(quote["strike"]))
        decision_at = datetime.fromisoformat(signal.decision_time_utc.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError, InvalidOperation) as exc:
        raise IndexForecastRouteError("option expiry, strike or candidate decision clock is invalid") from exc
    if expiry < config.exchange_date or not strike.is_finite() or strike <= 0:
        raise IndexForecastRouteError("expired or invalid option contract cannot route")
    if decision_at.tzinfo is None or decision_at.utcoffset() is None:
        raise IndexForecastRouteError("candidate decision clock must be timezone-aware")
    if decision_at < _time(payload["issued_at"], "issued_at"):
        raise IndexForecastRouteError("candidate decision predates its published forecast")
    direction, opposite = (("UP", "DOWN") if quote["option_type"] == "CE" else ("DOWN", "UP"))
    directional_probability = payload["probabilities"][direction]
    competing_probability = max(payload["probabilities"][opposite], payload["probabilities"]["FLAT"])
    if signal.side != "BUY" or directional_probability <= competing_probability:
        raise IndexForecastRouteError("candidate option right is inconsistent with issued directional forecast")
    quote_event_id = quote["quote_event_id"]
    if quote_event_id not in input_event_ids:
        raise IndexForecastRouteError("decision inputs must include the forecast's observed option quote")
    try:
        event, _ = runner.source_event(session_id, quote_event_id)
    except (AttributeError, KeyError, ValueError) as exc:
        raise IndexForecastRouteError("forecast quote event is absent from the paper session") from exc
    if any(marker in event.source.casefold() for marker in ("fixture", "replay", "synthetic", "backtest")):
        raise IndexForecastRouteError("replay, fixture, synthetic and backtest quotes cannot route")
    try:
        quote_matches = (
            Decimal(str(event.payload.get("bid"))) == Decimal(str(quote["bid"])) and
            Decimal(str(event.payload.get("ask"))) == Decimal(str(quote["ask"])) and
            Decimal(str(event.payload.get("bid_quantity"))) == Decimal(str(quote["bid_depth"])) and
            Decimal(str(event.payload.get("ask_quantity"))) == Decimal(str(quote["ask_depth"]))
        )
    except (InvalidOperation, TypeError, ValueError):
        quote_matches = False
    if (event.kind is not EventKind.QUOTE or event.instrument_id != signal.symbol or
            event.venue != quote["exchange"] or
            event.source != quote["source_id"] or
            event.event_time != _time(quote["observed_at"], "quote observation") or
            event.available_at != _time(quote["available_at"], "quote availability") or
            event.event_time.astimezone(IST).date() != config.exchange_date or
            event.received_at.astimezone(IST).date() != config.exchange_date or
            event.available_at > decision_at.astimezone(timezone.utc) or
            event.payload.get("source_snapshot_sha256") != quote["source_snapshot_sha256"] or not quote_matches):
        raise IndexForecastRouteError("paper journal quote does not match the forecast's observed snapshot")
    if signal.signal_payload.get("forecast_id") != forecast_id or \
            signal.signal_payload.get("forecast_payload_sha256") != payload_sha256 or \
            signal.signal_payload.get("forecast_model_sha256") != payload["model_sha256"]:
        raise IndexForecastRouteError("candidate signal does not bind the exact issued forecast")
    try:
        exit_policy = OptionExitPolicy.from_dict(signal.signal_payload.get("option_exit_policy", {}))
    except (IndexOptionMonitorError, TypeError) as exc:
        raise IndexForecastRouteError(f"candidate requires a valid frozen option exit policy: {exc}") from exc
    if (exit_policy.position_id != signal.decision_id or exit_policy.instrument_id != signal.symbol or
            exit_policy.underlying_index_id != payload["index_id"] or exit_policy.expiry != expiry or
            exit_policy.quantity != signal.quantity or exit_policy.lot_size != quote["lot_size"]):
        raise IndexForecastRouteError("frozen option exit policy differs from forecast contract or order size")
    cross_policy = config.constraints.get("index_cross_asset_risk_policy")
    cross_evidence = risk.get("cross_asset_exposure_evidence")
    try:
        if not isinstance(cross_policy, dict) or not isinstance(cross_evidence, dict):
            raise IndexPortfolioRiskError("frozen policy and sourced exposure evidence are required")
        exposure_verdict = evaluate_index_portfolio_risk(
            policy=cross_policy, evidence=cross_evidence, decision_at=decision_at)
    except IndexPortfolioRiskError as exc:
        raise IndexForecastRouteError(f"cross-asset portfolio risk gate failed closed: {exc}") from exc
    if type(risk.get("allowed")) is not bool:
        raise IndexForecastRouteError("risk verdict must explicitly allow or deny the candidate")
    risk = dict(risk)
    risk["allowed"] = bool(risk["allowed"] and exposure_verdict.allowed)
    risk["reason_codes"] = tuple(sorted({
        *(str(value) for value in risk.get("reason_codes", ())), *exposure_verdict.reason_codes,
    }))
    signal_payload = dict(signal.signal_payload)
    signal_payload["index_portfolio_risk"] = exposure_verdict.as_dict()
    signal_payload["index_portfolio_risk_evidence"] = dict(cross_evidence)
    signal = replace(signal, signal_payload=signal_payload)
    source_rows = manifest.get("sources")
    if not isinstance(source_rows, list):
        raise IndexForecastRouteError("decision manifest sources are required")
    risk_source_id = f"index-cross-asset-risk:{forecast_id}"
    if any(isinstance(row, dict) and row.get("source_id") == risk_source_id for row in source_rows):
        raise IndexForecastRouteError("decision manifest duplicates the cross-asset risk source")
    source_rows.append({
        "source_id": risk_source_id,
        "sha256": exposure_verdict.evidence_sha256,
        "published_at_utc": cross_evidence["observed_at_utc"],
        "received_at_utc": cross_evidence["received_at_utc"],
        "available_at_utc": cross_evidence["available_at_utc"],
    })

    forecast_source = {"source_id": f"index-forecast:{forecast_id}", "sha256": payload_sha256}
    sources = manifest.get("sources")
    if (not isinstance(sources, list) or not any(
            isinstance(row, dict) and row.get("source_id") == forecast_source["source_id"] and
            row.get("sha256") == forecast_source["sha256"] for row in sources)):
        raise IndexForecastRouteError("canonical manifest must bind the issued forecast record hash")
    if (manifest.get("decision_id") != signal.decision_id or
            manifest.get("decision_at_utc") != signal.decision_time_utc):
        raise IndexForecastRouteError("decision manifest identity or clock differs from the candidate")
    try:
        predicted_cost = Decimal(str(manifest["predicted_cost_fraction"]))
        expected_cost = Decimal(str(payload["expected_cost_bps"])) / Decimal(10_000)
        expected_net = Decimal(str(manifest["predicted_return_fraction"])) - predicted_cost
        probability = Decimal(str(manifest["forecast"]["probability_exceeds_cost"]))
    except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
        raise IndexForecastRouteError("calibrated option net-return evidence is incomplete") from exc
    if (not all(value.is_finite() for value in (predicted_cost, expected_net, probability)) or
            predicted_cost != expected_cost or expected_net <= 0 or not Decimal("0.5") < probability <= 1):
        raise IndexForecastRouteError("option forecast must show positive net value after exact frozen costs")
    try:
        return execute_candidate(
            runner, session_id=session_id, spec=spec, eligibility=eligibility, signal=signal,
            input_event_ids=input_event_ids, manifest=manifest, risk=risk, execution=execution,
        )
    except StrategyPipelineError as exc:
        raise IndexForecastRouteError(f"canonical paper strategy gates rejected forecast candidate: {exc}") from exc


__all__ = ["IndexForecastRouteError", "execute_index_forecast_candidate"]
