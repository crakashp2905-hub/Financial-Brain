"""Append-only local evidence ledger for prospective long-option paper intents.

Local timestamps and hashes make edits detectable inside this ledger, but they
are not independent timestamp attestations. No broker order path exists here.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import asdict
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb

from .options import OptionPaperError
from .options_runner import Intent, archive_quotes, run_intent
from financial_brain.forward_edge.evidence_labels import metadata

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)

PATH = Path("data/options_paper_forward.duckdb")
SCHEMA = """
CREATE TABLE IF NOT EXISTS intents (
    cohort VARCHAR NOT NULL, rule_version VARCHAR NOT NULL, signal_id VARCHAR NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL, decided_at TIMESTAMPTZ NOT NULL,
    planned_exit_at TIMESTAMPTZ NOT NULL, token BIGINT NOT NULL,
    payload JSON NOT NULL, payload_sha256 VARCHAR NOT NULL,
    PRIMARY KEY (cohort, rule_version, signal_id));
CREATE TABLE IF NOT EXISTS outcomes (
    cohort VARCHAR NOT NULL, rule_version VARCHAR NOT NULL, signal_id VARCHAR NOT NULL,
    evaluated_at TIMESTAMPTZ NOT NULL, intent_sha256 VARCHAR NOT NULL,
    result JSON NOT NULL, result_sha256 VARCHAR NOT NULL,
    PRIMARY KEY (cohort, rule_version, signal_id));
"""


def connect(path: Path = PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(SCHEMA)
    return con


def _payload(intent: Intent) -> str:
    values = asdict(intent)
    for name in ("decided_at", "planned_exit_at"):
        values[name] = values[name].isoformat()
    for name in ("max_entry_delay", "max_exit_delay", "max_quote_age"):
        values[f"{name}_seconds"] = values.pop(name).total_seconds()
    return json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def operational_context(intent: Intent) -> dict[str, str]:
    """Return the signed plan bindings for one prospective option-paper intent."""
    intent.validate()
    decision = intent.decided_at.astimezone(IST)
    if (decision.weekday() >= 5 or not SESSION_OPEN <= decision.time().replace(tzinfo=None) < SESSION_CLOSE):
        raise OptionPaperError("option intent decision must fall inside an NSE session")
    intent_sha256 = _digest(_payload(intent))
    runner_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    executor_sha256 = hashlib.sha256(Path(inspect.getfile(run_intent)).read_bytes()).hexdigest()
    strategy_sha256 = _digest(json.dumps(
        {"schema": "fb.option-paper-strategy-binding.v1", "rule_version": intent.rule_version,
         "option_evidence_sha256": intent.option_evidence_sha256,
         "runner_sha256": executor_sha256, "paper_ledger_sha256": runner_sha256},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False))
    return {
        "session_id": f"options-paper:{decision.date().isoformat()}:{intent.cohort}:{intent.rule_version}",
        "run_config_sha256": intent_sha256,
        "strategy_sha256": strategy_sha256,
        "strategy_id": f"options-paper:{intent.cohort}:{intent.rule_version}",
        "session_start_utc": datetime.combine(decision.date(), SESSION_OPEN, IST).astimezone(timezone.utc).isoformat(),
        "session_end_utc": datetime.combine(decision.date(), SESSION_CLOSE, IST).astimezone(timezone.utc).isoformat(),
    }


def record_intent(con, intent: Intent, *, operational_plan=None, approvals=None,
                  now: datetime | None = None) -> str:
    """Accept only a newly decided intent, before its possible paper entry."""
    from ..forward_edge.approvals import ApprovalReceiptStore
    from ..forward_edge.operational_authorization import (
        OperationalAuthorizationError, PaperOperationalPlan, authorize_paper_session,
    )

    intent.validate()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or not intent.decided_at <= now <= intent.decided_at + intent.max_entry_delay:
        raise OptionPaperError("intent must be recorded after decision and before its entry window closes")
    if isinstance(operational_plan, dict):
        try:
            operational_plan = PaperOperationalPlan.from_dict(operational_plan)
        except OperationalAuthorizationError as exc:
            raise OptionPaperError(f"invalid option paper operational plan: {exc}") from exc
    if not isinstance(operational_plan, PaperOperationalPlan) or not isinstance(approvals, ApprovalReceiptStore):
        raise OptionPaperError("a signed PAPER_SESSION_OPERATIONS plan and trusted approval store are required")
    try:
        expected = operational_context(intent)
    except (TypeError, ValueError, OSError) as exc:
        raise OptionPaperError(f"option operational context is invalid: {exc}") from exc
    for name in ("session_id", "run_config_sha256", "strategy_sha256", "strategy_id"):
        if getattr(operational_plan, name) != expected[name]:
            raise OptionPaperError(f"option operational plan has mismatched {name}")
    start = datetime.fromisoformat(expected["session_start_utc"])
    end = datetime.fromisoformat(expected["session_end_utc"])
    if (operational_plan.capital_source_kind != "PAPER_LEDGER"
            or operational_plan.session_start_utc.astimezone(timezone.utc) != start
            or operational_plan.session_end_utc.astimezone(timezone.utc) != end):
        raise OptionPaperError("option plan must bind paper-ledger capital and the exact NSE session")
    authorization = authorize_paper_session(operational_plan, approvals=approvals, now=now)
    if not authorization.authorized:
        raise OptionPaperError("option paper operational authorization denied: " + ",".join(authorization.reasons))
    _check_session_budget(con, intent, operational_plan, now=now)
    body = json.dumps({"intent": json.loads(_payload(intent)), "operational_plan": operational_plan.scope(),
                       "authorization": asdict(authorization)}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)
    digest = _digest(body)
    key = [intent.cohort, intent.rule_version, intent.signal_id]
    if con.execute("SELECT 1 FROM intents WHERE cohort=? AND rule_version=? AND signal_id=?", key).fetchone():
        raise OptionPaperError("intent identity already exists; amendments require a new signal id")
    con.execute("""INSERT INTO intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [*key, now, intent.decided_at, intent.planned_exit_at, intent.token, body, digest])
    return digest


def _check_session_budget(con, intent: Intent, plan, *, now: datetime) -> None:
    """Reserve worst-case premium risk across overlapping authorized option intents."""
    context = operational_context(intent)
    rows = con.execute("""SELECT i.payload_sha256, i.payload, o.result, o.result_sha256,
                                 o.intent_sha256
                          FROM intents AS i LEFT JOIN outcomes AS o
                            USING (cohort, rule_version, signal_id)""").fetchall()
    reserved = 0.0
    realized = 0.0
    session_prefix = f"options-paper:{context['session_id'].split(':')[1]}:"
    session_date = datetime.fromisoformat(context["session_start_utc"]).astimezone(IST).date()
    for payload_sha, payload_text, result_text, result_sha, outcome_intent_sha in rows:
        if payload_sha != _digest(str(payload_text)):
            raise OptionPaperError("existing option session intent failed its integrity check")
        try:
            registered = json.loads(str(payload_text))
        except (TypeError, json.JSONDecodeError) as exc:
            raise OptionPaperError("existing option intent has an invalid payload") from exc
        if not isinstance(registered, dict):
            raise OptionPaperError("existing option intent payload must be an object")
        if "operational_plan" not in registered:
            # Pre-gate option records have no verifiable risk reservation. Keep
            # same-day legacy exposure from being silently mixed into a fresh plan.
            try:
                legacy_decision = datetime.fromisoformat(registered["decided_at"]).astimezone(IST).date()
            except (KeyError, TypeError, ValueError) as exc:
                raise OptionPaperError("legacy option intent has no decision date for reconciliation") from exc
            if legacy_decision == session_date:
                raise OptionPaperError("same-day legacy option exposure requires manual reconciliation")
            continue
        try:
            old_intent = registered["intent"]
            old_plan = registered["operational_plan"]
        except (KeyError, TypeError) as exc:
            raise OptionPaperError("existing option session intent lacks authorization evidence") from exc
        if (not str(old_plan.get("session_id", "")).startswith(session_prefix)
                or old_plan.get("capital_source_id") != plan.capital_source_id
                or old_plan.get("capital_source_sha256") != plan.capital_source_sha256):
            continue
        for key in ("capital_source_kind", "allocated_capital_inr", "max_loss_per_trade_inr",
                    "max_daily_loss_inr", "max_drawdown_inr"):
            if old_plan.get(key) != str(getattr(plan, key)):
                raise OptionPaperError("option session capital source and portfolio limits must remain frozen")
        risk_limit = float(old_plan["max_loss_per_trade_inr"])
        closed = result_text is not None
        if closed:
            if result_sha != _digest(str(result_text)) or outcome_intent_sha != payload_sha:
                raise OptionPaperError("existing option session outcome failed its integrity check")
            result = json.loads(str(result_text))
            if result.get("status") == "CLOSED":
                realized += float(result.get("net_pnl_inr") or 0.0)
            elif result.get("status") == "NO_EXIT_QUOTE":
                reserved += risk_limit
            continue
        decided_at = datetime.fromisoformat(old_intent["decided_at"])
        exit_at = datetime.fromisoformat(old_intent["planned_exit_at"])
        if exit_at > now and decided_at <= now:
            reserved += risk_limit
    new_risk = float(plan.max_loss_per_trade_inr)
    if realized - reserved - new_risk <= -float(plan.max_daily_loss_inr):
        raise OptionPaperError("approved options daily loss limit has been reached")
    if reserved + new_risk > float(plan.allocated_capital_inr):
        raise OptionPaperError("approved options allocated-capital budget is exhausted")
    if realized - reserved - new_risk <= -float(plan.max_drawdown_inr):
        raise OptionPaperError("approved options drawdown budget is exhausted")


def record_outcome(con, quote_con, intent: Intent, *, now: datetime | None = None) -> dict:
    """Resolve once after the predeclared exit window, preserving missing fills."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now <= intent.planned_exit_at + intent.max_exit_delay:
        raise OptionPaperError("outcome cannot be recorded before the exit window closes")
    key = [intent.cohort, intent.rule_version, intent.signal_id]
    row = con.execute("""SELECT payload_sha256, payload FROM intents
                         WHERE cohort=? AND rule_version=? AND signal_id=?""", key).fetchone()
    if row is None or row[0] != _digest(str(row[1])):
        raise OptionPaperError("registered intent is missing or has changed")
    try:
        registered = json.loads(str(row[1]))
    except json.JSONDecodeError as exc:
        raise OptionPaperError("registered intent has no verifiable operational authorization") from exc
    if (not isinstance(registered, dict) or set(registered) != {"intent", "operational_plan", "authorization"}
            or registered["intent"] != json.loads(_payload(intent))
            or not isinstance(registered["operational_plan"], dict)
            or not isinstance(registered["authorization"], dict)
            or registered["authorization"].get("authorized") is not True
            or registered["authorization"].get("broker_orders") is not False):
        raise OptionPaperError("registered intent is missing or has changed")
    if con.execute("SELECT 1 FROM outcomes WHERE cohort=? AND rule_version=? AND signal_id=?", key).fetchone():
        raise OptionPaperError("outcome already recorded")
    result = run_intent(intent, archive_quotes(quote_con, intent))
    if result.get("status") == "CLOSED":
        premium = float(result["entry_premium_inr"])
        plan = registered["operational_plan"]
        limit = min(float(plan["max_loss_per_trade_inr"]), float(plan["allocated_capital_inr"]))
        if premium > limit:
            result = {**result, "status": "SKIPPED_CAPITAL_LIMIT", "reason": "APPROVED_OPTION_DEBIT_LIMIT",
                      "net_pnl_inr": None, "gross_pnl_inr": None, "charges_inr": None,
                      "costs_inr": None, "capital_limit_inr": limit}
    # A locally recorded intent is prospective only if the local write preceded
    # the observed entry quote. This still needs an external clock attestation.
    recorded_at = con.execute("""SELECT recorded_at FROM intents
                                WHERE cohort=? AND rule_version=? AND signal_id=?""", key).fetchone()[0]
    if result.get("entry_at") is not None and result["entry_at"] <= recorded_at:
        raise OptionPaperError("entry quote did not follow the recorded intent")
    result["mode"] = "local_paper"
    result.update(metadata("local_paper"))
    body = json.dumps(result, sort_keys=True, default=str, separators=(",", ":"))
    con.execute("INSERT INTO outcomes VALUES (?, ?, ?, ?, ?, ?, ?)",
                [*key, now, row[0], body, _digest(body)])
    return result


def audit(con) -> dict:
    """Check local payload integrity and missing outcomes, never claim external proof."""
    intents = con.execute("SELECT cohort, rule_version, signal_id, payload, payload_sha256 FROM intents").fetchall()
    outcomes = con.execute("SELECT cohort, rule_version, signal_id, result, result_sha256 FROM outcomes").fetchall()
    bad_intents = [r[:3] for r in intents if _digest(str(r[3])) != r[4]]
    bad_outcomes = [r[:3] for r in outcomes if _digest(str(r[3])) != r[4]]
    closed = {r[:3] for r in outcomes}
    return {"intents": len(intents), "outcomes": len(outcomes), **metadata("local_paper"),
            "pending": len(intents) - len(closed), "invalid_intents": bad_intents,
            "invalid_outcomes": bad_outcomes, "external_timestamp_attested": False}


def cohort_report(con, *, cohort: str, rule_version: str) -> dict:
    """Reconcile a frozen cohort, retaining unresolved and no-fill intents in its denominator."""
    rows = con.execute("""SELECT i.signal_id, i.payload_sha256, i.payload,
                                o.intent_sha256, o.result, o.result_sha256
                         FROM intents AS i LEFT JOIN outcomes AS o
                           USING (cohort, rule_version, signal_id)
                         WHERE i.cohort=? AND i.rule_version=?
                         ORDER BY i.signal_id""", [cohort, rule_version]).fetchall()
    summary: dict[str, Any] = {"cohort": cohort, "rule_version": rule_version, "intents": len(rows),
                               "pending": 0, "closed": 0, "no_entry": 0, "net_pnl_inr": 0.0,
                               "costs_inr": 0.0, "invalid": [], "evidence_class": "LOCAL_PAPER",
                               "independently_attested": False}
    for signal_id, intent_hash, intent_payload, outcome_hash, result_payload, result_hash in rows:
        if _digest(str(intent_payload)) != intent_hash:
            summary["invalid"].append({"signal_id": signal_id, "record": "intent"})
        if result_payload is None:
            summary["pending"] += 1
            continue
        summary["closed"] += 1
        result_text = str(result_payload)
        if outcome_hash != intent_hash or _digest(result_text) != result_hash:
            summary["invalid"].append({"signal_id": signal_id, "record": "outcome"})
        result = json.loads(result_text)
        if result.get("status") in {"NO_ENTRY_QUOTE", "SKIPPED_CAPITAL_LIMIT"}:
            summary["no_entry"] += 1
        if result.get("net_pnl_inr") is not None:
            summary["net_pnl_inr"] += float(result["net_pnl_inr"])
        if result.get("costs_inr") is not None:
            summary["costs_inr"] += float(result["costs_inr"])
    return summary
