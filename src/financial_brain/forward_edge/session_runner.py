"""Durable normalized-event, manifest, risk and paper execution session runner."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import InvalidOperation, ROUND_CEILING, ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, cast
from zoneinfo import ZoneInfo

from financial_brain.evidence.decision_manifest import ManifestError, canonical_bytes
from financial_brain.forward_edge.execution_scenario import (
    ScenarioFill,
    evaluate_depth_scenario,
    evaluate_passive_scenario,
)
from financial_brain.forward_edge.data_profiles import (
    DataProfileError,
    profiles_from_constraints,
    validate_profile_event,
)
from financial_brain.forward_edge.durable import DurableJournalError, DurableSessionJournal
from financial_brain.forward_edge.heartbeats import SessionHeartbeatLedger
from financial_brain.forward_edge.operating_mode import (
    OperatingMode,
    OperatingModeError,
    OperatingModeLedger,
)
from financial_brain.forward_edge.session_recovery import (
    RecoveryLedgerError,
    SessionRecoveryLedger,
)
from financial_brain.forward_edge.data_permissions import DataPermission, DataUse
from financial_brain.forward_edge.data_distribution import DistributionThresholds, compare_windows
from financial_brain.forward_edge.instrument_rules import InstrumentRuleBook, InstrumentRuleError
from financial_brain.forward_edge.approvals import ApprovalReceiptStore
from financial_brain.forward_edge.operational_authorization import (
    OperationalAuthorizationError, PaperOperationalPlan, authorize_paper_session, receipt_sha256,
)
from financial_brain.forward_edge.clock import ClockProvider, SystemClock, capture_local_time
from financial_brain.forward_edge.intent_timing import create_timed_intent
from financial_brain.forward_edge.incident_lifecycle import (
    IncidentLifecycleError,
    IncidentLifecycleLedger,
)
from financial_brain.forward_edge.market_data import executable_quote
from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.transaction_cost_attribution import (
    TransactionCostAttributionError,
    attribute_transaction_costs,
)
from financial_brain.forward_edge.order_journal import OrderEvent, OrderJournal, OrderJournalError
from financial_brain.forward_edge.provenance import repository_provenance
from financial_brain.forward_edge.quote_archive import QuoteArchive
from financial_brain.forward_edge.session_state import (
    ForwardRunConfig,
    ForwardSessionStore,
    SessionState,
)
from financial_brain.kernel.units import BasisPoints, Price, UnitError, WholeUnits
from financial_brain.portfolio.durable_reservations import (
    DurableReservationLedger,
    ReservationError,
    ReservationPolicy,
    ReservationRequest,
)
from financial_brain.forward_edge.session_ops import REQUIRED_PREFLIGHT
from financial_brain.forward_edge.venue_calendar import VenueCalendar
from financial_brain.learning.lifecycle import LearningLifecycle, LearningLifecycleError, TrialIdentity

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_MAX_QUOTE_AGE_MS = 5_000
EXECUTABLE_DECISION_OUTCOMES = frozenset({"TRADE", "CLOSE_POSITION"})
log = logging.getLogger("forward_session_runner")


def _timing_telemetry(records: dict[str, Any]) -> dict[str, Any]:
    """Join session clocks by decision while keeping absent stages explicitly unknown."""
    events = {row["event_id"]: row for row in records["events"]}
    risk_by_decision = {row["decision_id"]: row for row in records["risk_verdicts"]}
    intents: dict[str, list[dict[str, Any]]] = {}
    for intent in records["intents"]:
        intents.setdefault(intent["decision_id"], []).append(intent)
    receipts = {row["order_id"]: row for row in records["execution_receipts"]}
    order_events: dict[str, list[dict[str, Any]]] = {}
    for row in records["order_events"]:
        order_events.setdefault(row["paper_order_id"], []).append(row)
    audit_times = {(row["kind"], row["record_id"]): row["occurred_at"] for row in records["audit_log"]}

    signals = []
    for decision in records["decisions"]:
        decision_id = decision["decision_id"]
        input_events = [events[event_id] for event_id in decision["input_event_ids"]
                        if event_id in events]
        source_clocks = [{
            "event_id": event["event_id"], "source": event["source"],
            "event_time": event.get("event_time"), "source_at": event.get("source_at"),
            "exchange_at": event.get("exchange_at"), "received_at": event.get("received_at"),
            "available_at": event.get("available_at"), "ingested_at": event.get("ingested_at"),
            "ingest_clock_source": event.get("ingest_clock_source"),
        } for event in input_events]
        order_rows = intents.get(decision_id, [])
        order_timing = []
        for intent in order_rows:
            order_id = intent["order_id"]
            receipt = receipts.get(order_id)
            history = order_events.get(order_id, [])
            fills = [{"occurred_at": event["occurred_at"], "state": event["state"],
                      "filled_quantity": event["filled_quantity"], "price": event["price"]}
                     for event in history if event["state"] in {"PARTIAL", "FILLED"}]
            order_timing.append({
                "order_id": order_id,
                "intent_at": intent.get("simulated_at"),
                "as_of": intent.get("as_of"),
                "first_executable_after": intent.get("first_executable_after"),
                "expires_at": intent.get("expires_at"),
                "last_good_quote_age_ms": intent.get("last_good_quote_age_ms"),
                "execution_method": intent.get("execution_style"),
                "intent_ledger_recorded_at": audit_times.get(("paper_intent", f"paper_intent:{order_id}")),
                "simulated_arrival_earliest_at": intent.get("earliest_fill_time"),
                "oms_states": [{"state": event["state"], "occurred_at": event["occurred_at"]}
                               for event in history],
                "simulated_arrival_submitted_at": next(
                    (event["occurred_at"] for event in history if event["state"] == "SUBMITTED"), None),
                "execution_status": receipt.get("status") if receipt else "NO_RECEIPT",
                "simulated_fill_at": fills[0]["occurred_at"] if fills else None,
                "execution_ledger_recorded_at": audit_times.get(
                    ("execution_receipt", f"execution_receipt:{order_id}")),
                "fills": fills,
            })
        payload = decision.get("payload") or {}
        # Free-form decision payloads are not custody for a risk-stop or exit event.
        # Keep caller declarations visible as unverified metadata, never as observed timing.
        declared_risk_stop = payload.get("risk_stop_triggered_at")
        declared_position_role = payload.get("position_role")
        risk_record = risk_by_decision.get(decision_id, {})
        missing = []
        if not source_clocks:
            missing.append("SOURCE_EVENT_CLOCKS")
        if any(not event.get("source_at") for event in source_clocks):
            missing.append("SOURCE_TIMESTAMP")
        if any(not event.get("exchange_at") for event in source_clocks):
            missing.append("EXCHANGE_TIMESTAMP")
        if any(not event.get("received_at") for event in source_clocks):
            missing.append("LOCAL_RECEIPT_TIMESTAMP")
        if not decision.get("feature_ready_at"):
            missing.append("FEATURE_READY_TIMESTAMP")
        if not decision.get("feature_started_at"):
            missing.append("FEATURE_COMPUTATION_START_TIMESTAMP")
        if not decision.get("model_inference_started_at") or not decision.get("model_inference_completed_at"):
            missing.append("MODEL_INFERENCE_TIMESTAMPS")
        executable_decision = decision["outcome"] in EXECUTABLE_DECISION_OUTCOMES
        if executable_decision and not risk_record:
            missing.append("OMS_RISK_ASSESSMENT_TIMESTAMP")
        if executable_decision and not order_timing:
            missing.append("SIMULATED_ORDER_OR_FILL")
        if executable_decision and not any(row["fills"] for row in order_timing):
            missing.append("SIMULATED_FILL_TIMESTAMP")
        if executable_decision and not any(row["simulated_arrival_submitted_at"] for row in order_timing):
            missing.append("SIMULATED_ORDER_ARRIVAL_TIMESTAMP")
        if executable_decision and not any(row["execution_ledger_recorded_at"] for row in order_timing):
            missing.append("EXECUTION_LEDGER_RECORD_TIMESTAMP")
        if decision["outcome"] == "TRADE":
            missing.append("RISK_STOP_TRIGGER_TIMESTAMP")
        if executable_decision:
            missing.append("EXIT_ROLE_OR_EXECUTION_TIMESTAMP")
        signals.append({
            "decision_id": decision_id, "strategy_id": decision["strategy_id"],
            "outcome": decision["outcome"], "source_clocks": source_clocks,
            "as_of": decision.get("as_of"),
            "first_executable_after": min((row["first_executable_after"] for row in order_timing
                                            if row["first_executable_after"]), default=None),
            "expires_at": min((row["expires_at"] for row in order_timing if row["expires_at"]), default=None),
            "last_good_quote_age_ms": decision.get("last_good_quote_age_ms"),
            "execution_method": sorted({row["execution_method"] for row in order_timing
                                        if row["execution_method"]}),
            "feature_computation_started_at": decision.get("feature_started_at"),
            "feature_ready_at": decision.get("feature_ready_at"),
            "model_inference_started_at": decision.get("model_inference_started_at"),
            "model_inference_completed_at": decision.get("model_inference_completed_at"),
            "signal_decision_at": decision["decided_at"],
            "decision_ledger_recorded_at": audit_times.get(("decision", f"decision:{decision_id}")),
            "oms_risk_assessed_at": risk_record.get("assessed_at"),
            "risk_ledger_recorded_at": audit_times.get(
                ("risk_verdict", f"risk_verdict:{risk_record['verdict_id']}")) if risk_record else None,
            "oms_risk_allowed": risk_record.get("allowed"),
            "orders": order_timing, "risk_stop_triggered_at": None,
            "caller_declared_risk_stop_at_unverified": declared_risk_stop,
            "caller_declared_position_role_unverified": declared_position_role,
            "exit_execution": [],
            "missing_stages": sorted(set(missing)),
            "status": "COMPLETE" if not missing else "INCOMPLETE",
        })
    return {"schema": "fb.forward_session_timing_telemetry.v1", "signals": signals,
            "signal_count": len(signals), "complete_signal_count": sum(
                signal["status"] == "COMPLETE" for signal in signals),
            "claim_scope": "PAPER_SESSION_EVIDENCE"}


class ForwardSessionRunnerError(ValueError):
    """Session runner rejected an event, decision or lifecycle operation."""


def _validate_completed_bar(event: MarketEvent, session_open_at: datetime,
                            session_close_at: datetime) -> None:
    """Require a complete bar to fit an official session-relative interval."""
    payload = event.payload
    try:
        if (session_open_at.tzinfo is None or session_open_at.utcoffset() is None or
                session_close_at.tzinfo is None or session_close_at.utcoffset() is None):
            raise ValueError("sourced session bounds must be timezone-aware")
        interval = payload.get("interval_seconds")
        if type(interval) is not int or interval not in {60, 300, 900}:
            raise ValueError("bar interval must be 60, 300 or 900 seconds")
        raw_start, raw_end = payload.get("bar_start_at"), payload.get("bar_end_at")
        if not isinstance(raw_start, str) or not isinstance(raw_end, str):
            raise ValueError("bar start and end timestamps are required")
        start, end = datetime.fromisoformat(raw_start), datetime.fromisoformat(raw_end)
        if (start.tzinfo is None or start.utcoffset() is None or
                end.tzinfo is None or end.utcoffset() is None):
            raise ValueError("bar start and end timestamps must include timezone offsets")
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        opens = session_open_at.astimezone(timezone.utc)
        closes = session_close_at.astimezone(timezone.utc)
        interval_delta = timedelta(seconds=interval)
        if end - start != interval_delta or event.event_time != end:
            raise ValueError("bar timestamps do not match the declared complete interval")
        if start < opens or end > closes:
            raise ValueError("bar interval is outside the official exchange session")
        elapsed = start - opens
        if elapsed % interval_delta != timedelta(0):
            raise ValueError("bar interval is not aligned to the official exchange session open")
        if event.received_at < end or event.available_at < end:
            raise ValueError("completed bar arrived before its interval ended")
    except (TypeError, ValueError) as exc:
        raise ForwardSessionRunnerError(f"completed bar rejected: {exc}") from exc


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False,
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_expected_value_forecast(value: object, *, decision_at: datetime) -> dict[str, Any]:
    """Validate the immutable EV snapshot published before its decision/execution clock."""
    fields = {"candidate_id", "version", "forecasted_at_utc", "predicted_return_fraction",
              "predicted_cost_fraction", "expected_net_fraction", "forecast", "model_sha256",
              "cost_model_sha256"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ForwardSessionRunnerError("candidate requires a complete expected-value forecast snapshot")
    if not isinstance(value["candidate_id"], str) or not value["candidate_id"].strip():
        raise ForwardSessionRunnerError("expected-value forecast candidate_id is required")
    if type(value["version"]) is not int or value["version"] < 1:
        raise ForwardSessionRunnerError("expected-value forecast version must be a positive integer")
    for label in ("model_sha256", "cost_model_sha256"):
        if re.fullmatch(r"[0-9a-f]{64}", str(value[label])) is None:
            raise ForwardSessionRunnerError(f"expected-value forecast {label} must be SHA-256")
    try:
        forecasted_at = datetime.fromisoformat(str(value["forecasted_at_utc"]).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ForwardSessionRunnerError("expected-value forecast timestamp must be ISO-8601") from exc
    if forecasted_at.tzinfo is None or forecasted_at.utcoffset() is None:
        raise ForwardSessionRunnerError("expected-value forecast timestamp must include a timezone")
    forecasted_at = forecasted_at.astimezone(timezone.utc)
    if forecasted_at > decision_at.astimezone(timezone.utc):
        raise ForwardSessionRunnerError("expected-value forecast must be published before its decision clock")
    decimal_fields = ("predicted_return_fraction", "predicted_cost_fraction", "expected_net_fraction")
    numbers: dict[str, Decimal] = {}
    for label in decimal_fields:
        raw = value[label]
        if not isinstance(raw, str):
            raise ForwardSessionRunnerError(f"expected-value forecast {label} must be a decimal string")
        try:
            number = Decimal(raw)
        except InvalidOperation as exc:
            raise ForwardSessionRunnerError(f"expected-value forecast {label} is invalid") from exc
        if not number.is_finite():
            raise ForwardSessionRunnerError(f"expected-value forecast {label} must be finite")
        numbers[label] = number
    if numbers["predicted_cost_fraction"] < 0 or numbers["predicted_cost_fraction"] >= 1:
        raise ForwardSessionRunnerError("expected-value forecast cost must be in [0, 1)")
    if numbers["expected_net_fraction"] != (
            numbers["predicted_return_fraction"] - numbers["predicted_cost_fraction"]):
        raise ForwardSessionRunnerError("expected-value forecast net value must equal gross forecast less costs")
    distribution = value["forecast"]
    expected_distribution_fields = {"p10_fraction", "p50_fraction", "p90_fraction", "probability_exceeds_cost"}
    if not isinstance(distribution, dict) or set(distribution) != expected_distribution_fields:
        raise ForwardSessionRunnerError("expected-value forecast distribution is incomplete")
    parsed: dict[str, Decimal] = {}
    for label, raw in distribution.items():
        if not isinstance(raw, str):
            raise ForwardSessionRunnerError("expected-value forecast distribution values must be decimal strings")
        try:
            parsed[label] = Decimal(raw)
        except InvalidOperation as exc:
            raise ForwardSessionRunnerError("expected-value forecast distribution contains an invalid value") from exc
        if not parsed[label].is_finite():
            raise ForwardSessionRunnerError("expected-value forecast distribution must be finite")
    if (parsed["p10_fraction"] > parsed["p50_fraction"] or
            parsed["p50_fraction"] > parsed["p90_fraction"] or
            not Decimal(0) <= parsed["probability_exceeds_cost"] <= Decimal(1)):
        raise ForwardSessionRunnerError("expected-value forecast distribution is not ordered or calibrated")
    return {**value, "forecasted_at_utc": forecasted_at.isoformat(),
            "forecast": dict(sorted(distribution.items()))}


def _validate_live_paper_freeze(config: ForwardRunConfig) -> None:
    """Require a complete, hash-bound strategy and policy snapshot before LIVE_PAPER opens."""
    constraints = config.constraints
    parameters = constraints.get("strategy_parameters")
    parameter_sha = constraints.get("strategy_parameters_sha256")
    risk_limits = constraints.get("risk_limits")
    interval = constraints.get("signal_interval_seconds")
    if not isinstance(parameters, dict) or not parameters:
        raise ForwardSessionRunnerError("LIVE_PAPER requires frozen strategy_parameters")
    if parameter_sha != _canonical_sha256(parameters):
        raise ForwardSessionRunnerError("LIVE_PAPER strategy parameter hash differs from frozen parameters")
    if not isinstance(risk_limits, dict) or not risk_limits:
        raise ForwardSessionRunnerError("LIVE_PAPER requires explicit frozen risk_limits")
    if type(interval) is not int or interval not in {60, 300, 900}:
        raise ForwardSessionRunnerError("LIVE_PAPER requires a supported frozen signal_interval_seconds")
    if not isinstance(constraints.get("cost_schedule"), dict):
        raise ForwardSessionRunnerError("LIVE_PAPER requires a versioned frozen cost_schedule")


class ForwardSessionRunner:
    """Persist event and decision evidence from any adapter using normalized MarketEvent rows.

    This runner deliberately has no physical-order operation. It persists source events, canonical decision
    manifests, risk verdicts and simulated paper execution receipts; it does not claim independent timestamp
    custody or cost-complete net P&L.
    """

    def __init__(self, state: ForwardSessionStore, journal_path: Path, *,
                 clock: ClockProvider | None = None,
                 operational_actor_keys: Mapping[str, bytes] | None = None,
                 learning_lifecycle: LearningLifecycle | None = None) -> None:
        self.state_store = state
        self.clock = clock or SystemClock()
        self.learning_lifecycle = learning_lifecycle
        self._authorized_live_sessions: dict[str, tuple[str, datetime]] = {}
        self.journal_path = Path(journal_path)
        self.operational_approvals = None
        if operational_actor_keys is not None:
            self.operational_approvals = ApprovalReceiptStore(
                self.journal_path.with_name(f"{self.journal_path.stem}-operational-approvals.sqlite"),
                trusted_actor_keys=operational_actor_keys)
        self.provenance = repository_provenance(entry_point="ForwardSessionRunner")
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.journal_path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        from .persistent_killswitch import PersistentKillSwitch
        self.paper_kill_switch = PersistentKillSwitch(
            self.journal_path, switch_id="forward-paper-entry", connection=self._con)
        self.incident_lifecycle = IncidentLifecycleLedger(self._con)
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_events (
            session_id TEXT NOT NULL, event_id TEXT NOT NULL, kind TEXT NOT NULL,
            available_at TEXT NOT NULL, ingested_at TEXT, ingest_clock_source TEXT,
            event_sha256 TEXT NOT NULL, event_json TEXT NOT NULL,
            PRIMARY KEY(session_id, event_id))""")
        event_columns = {row[1] for row in self._con.execute("PRAGMA table_info(runner_events)")}
        if "ingested_at" not in event_columns:
            self._con.execute("ALTER TABLE runner_events ADD COLUMN ingested_at TEXT")
        if "ingest_clock_source" not in event_columns:
            self._con.execute("ALTER TABLE runner_events ADD COLUMN ingest_clock_source TEXT")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_decisions (
            session_id TEXT NOT NULL, decision_id TEXT NOT NULL, strategy_id TEXT NOT NULL,
            outcome TEXT NOT NULL, decided_at TEXT NOT NULL, record_sha256 TEXT NOT NULL,
            record_json TEXT NOT NULL, PRIMARY KEY(session_id, decision_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_risk_verdicts (
            session_id TEXT NOT NULL, decision_id TEXT NOT NULL, verdict_id TEXT NOT NULL,
            allowed INTEGER NOT NULL, record_sha256 TEXT NOT NULL, record_json TEXT NOT NULL,
            PRIMARY KEY(session_id, decision_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_decision_manifests (
            session_id TEXT NOT NULL, decision_id TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
            manifest_json TEXT NOT NULL, PRIMARY KEY(session_id, decision_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_data_rejections (
            session_id TEXT NOT NULL, rejection_id TEXT NOT NULL, record_sha256 TEXT NOT NULL,
            record_json TEXT NOT NULL, PRIMARY KEY(session_id, rejection_id))""")
        self.durable = DurableSessionJournal(self._con)
        self.heartbeats = SessionHeartbeatLedger(self._con)
        self.operating_modes = OperatingModeLedger(self._con)
        self.recovery = SessionRecoveryLedger(self._con)
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_session_reports (
            session_id TEXT PRIMARY KEY, status TEXT NOT NULL, report_sha256 TEXT NOT NULL,
            report_json TEXT NOT NULL)""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_checkpoints (
            session_id TEXT NOT NULL, checkpoint_id TEXT NOT NULL, phase TEXT NOT NULL,
            checkpoint_sha256 TEXT NOT NULL, checkpoint_json TEXT NOT NULL,
            PRIMARY KEY(session_id, checkpoint_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS runner_event_cursors (
            session_id TEXT NOT NULL, consumer_id TEXT NOT NULL, event_offset INTEGER NOT NULL,
            event_id TEXT NOT NULL, updated_at TEXT NOT NULL, cursor_sha256 TEXT NOT NULL,
            PRIMARY KEY(session_id, consumer_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS paper_intents (
            session_id TEXT NOT NULL, order_id TEXT NOT NULL, decision_id TEXT NOT NULL,
            event_id TEXT NOT NULL, request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL,
            PRIMARY KEY(session_id, order_id))""")
        self._con.execute("""CREATE TABLE IF NOT EXISTS paper_execution_receipts (
            session_id TEXT NOT NULL, order_id TEXT NOT NULL, receipt_sha256 TEXT NOT NULL,
            receipt_json TEXT NOT NULL, PRIMARY KEY(session_id, order_id))""")
        self.order_journal = OrderJournal(connection=self._con)
        self._con.commit()
        # Keep simulated execution acknowledgements beside the journal and receipt rows.
        # Existing per-run outbox files are imported once so a restart across this migration
        # does not forget a PENDING, DISPATCHED, or reconciled outcome.
        from financial_brain.kernel.events import EventKernel

        EventKernel(connection=self._con).close()
        self._con.execute("CREATE TABLE IF NOT EXISTS runner_migrations (migration_id TEXT PRIMARY KEY)")
        self._con.execute("""CREATE TABLE IF NOT EXISTS learning_lifecycle_outbox (
            session_id TEXT PRIMARY KEY, trial_id TEXT NOT NULL, event_id TEXT UNIQUE NOT NULL,
            event_json TEXT NOT NULL, event_sha256 TEXT NOT NULL,
            delivered INTEGER NOT NULL DEFAULT 0 CHECK (delivered IN (0,1)),
            lifecycle_event_sha256 TEXT)""")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS learning_lifecycle_outbox_event_immutable "
                          "BEFORE UPDATE OF session_id,trial_id,event_id,event_json,event_sha256 "
                          "ON learning_lifecycle_outbox BEGIN "
                          "SELECT RAISE(ABORT,'learning lifecycle outbox events are immutable'); END")
        self._migrate_legacy_outbox()

    def _migrate_legacy_outbox(self) -> None:
        migration_id = "paper_outbox_to_session_journal_v1"
        done = self._con.execute("SELECT 1 FROM runner_migrations WHERE migration_id=?",
                                 [migration_id]).fetchone()
        legacy_path = self.journal_path.with_name(f"{self.journal_path.stem}-outbox.sqlite")
        if done or not legacy_path.is_file():
            return
        try:
            with sqlite3.connect(str(legacy_path)) as legacy:
                outbox_rows = legacy.execute(
                    "SELECT key, state, reconciled_by FROM outbox ORDER BY key").fetchall()
                reconciliation_rows = legacy.execute(
                    "SELECT key, took_effect, reconciled_by FROM reconciliations "
                    "ORDER BY reconciliation_id").fetchall()
        except sqlite3.Error as exc:
            raise ForwardSessionRunnerError("legacy paper outbox cannot be migrated") from exc
        try:
            self._con.execute("BEGIN IMMEDIATE")
            for row in outbox_rows:
                existing = self._con.execute("SELECT state, reconciled_by FROM outbox WHERE key=?",
                                             [row[0]]).fetchone()
                if existing is not None and tuple(existing) != tuple(row[1:]):
                    raise ForwardSessionRunnerError("legacy outbox conflicts with journal outbox state")
                self._con.execute("INSERT OR IGNORE INTO outbox (key,state,reconciled_by) VALUES (?,?,?)", row)
            for key, took_effect, actor in reconciliation_rows:
                present = self._con.execute(
                    "SELECT 1 FROM reconciliations WHERE key=? AND took_effect=? AND reconciled_by=?",
                    [key, took_effect, actor]).fetchone()
                if present is None:
                    self._con.execute("INSERT INTO reconciliations (key,took_effect,reconciled_by) VALUES (?,?,?)",
                                      [key, took_effect, actor])
            self._con.execute("INSERT INTO runner_migrations VALUES (?)", [migration_id])
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise

    def _outbox_kernel(self):
        from financial_brain.kernel.events import EventKernel

        return EventKernel(connection=self._con)

    def _max_quote_age(self, session_id: str) -> int:
        value = self.state_store.config(session_id).constraints.get(
            "max_quote_age_ms", DEFAULT_MAX_QUOTE_AGE_MS)
        if type(value) is not int or value < 0:
            raise ForwardSessionRunnerError("max_quote_age_ms must be a non-negative integer in run constraints")
        return value

    def close(self) -> None:
        self.paper_kill_switch.close()
        self._con.close()
        if self.operational_approvals is not None:
            self.operational_approvals.close()

    def _operational_authorization_record(self, session_id: str, config: ForwardRunConfig,
                                          now: datetime, plan: PaperOperationalPlan | None
                                          ) -> tuple[bool, dict[str, Any]]:
        if config.mode != "LIVE_PAPER":
            return True, {"required": False}
        reasons: list[str] = []
        if self.operational_approvals is None:
            reasons.append("TRUSTED_OPERATIONAL_APPROVAL_STORE_NOT_CONFIGURED")
        if not isinstance(plan, PaperOperationalPlan):
            reasons.append("SIGNED_PAPER_OPERATIONAL_PLAN_MISSING")
        if isinstance(plan, PaperOperationalPlan):
            if plan.session_id != session_id:
                reasons.append("OPERATIONAL_PLAN_SESSION_ID_MISMATCH")
            if plan.run_config_sha256 != config.sha256():
                reasons.append("OPERATIONAL_PLAN_RUN_CONFIG_MISMATCH")
            if plan.strategy_sha256 != config.strategy_sha256:
                reasons.append("OPERATIONAL_PLAN_STRATEGY_MISMATCH")
            if plan.allocated_capital_inr != Decimal(config.capital):
                reasons.append("OPERATIONAL_PLAN_CAPITAL_MISMATCH")
        if reasons:
            return False, {"required": True, "authorized": False, "reasons": reasons,
                           "plan_scope": plan.scope() if plan is not None else None}
        assert plan is not None and self.operational_approvals is not None
        try:
            receipt = authorize_paper_session(plan, approvals=self.operational_approvals, now=now)
        except OperationalAuthorizationError as exc:
            return False, {"required": True, "authorized": False,
                           "reasons": ["OPERATIONAL_AUTHORIZATION_INVALID", str(exc)],
                           "plan_scope": plan.scope()}
        body = {"authorized": receipt.authorized, "plan_id": receipt.plan_id,
                "scope_sha256": receipt.scope_sha256, "reasons": list(receipt.reasons),
                "actor_id": receipt.actor_id,
                "approval_expires_at_utc": receipt.approval_expires_at_utc,
                "approval_signature_sha256": receipt.approval_signature_sha256,
                "capital_source_sha256": receipt.capital_source_sha256,
                "broker_orders": receipt.broker_orders,
                "receipt_sha256": receipt_sha256(receipt),
                "plan_scope": plan.scope()}
        return receipt.authorized, {"required": True, **body}

    def _require_live_operational_authorization(self, session_id: str, config: ForwardRunConfig,
                                                now: datetime, plan: PaperOperationalPlan | None) -> None:
        allowed, record = self._operational_authorization_record(session_id, config, now, plan)
        if config.mode == "LIVE_PAPER" and not allowed:
            self._authorized_live_sessions.pop(session_id, None)
            reasons = ",".join(record.get("reasons", ()))
            raise ForwardSessionRunnerError(f"LIVE_PAPER operational authorization rejected: {reasons}")
        if config.mode == "LIVE_PAPER":
            assert plan is not None
            self._authorized_live_sessions[session_id] = (
                config.sha256(), plan.session_end_utc.astimezone(timezone.utc))

    def _require_live_session_latch(self, session_id: str, config: ForwardRunConfig,
                                    at: datetime) -> None:
        if config.mode != "LIVE_PAPER":
            return
        authorization = self._authorized_live_sessions.get(session_id)
        if authorization is None or authorization[0] != config.sha256():
            raise ForwardSessionRunnerError(
                "LIVE_PAPER session requires begin/resume with a current signed operational authorization")
        if at.tzinfo is None or at.utcoffset() is None:
            raise ForwardSessionRunnerError("LIVE_PAPER authorization check needs an aware event clock")
        if at.astimezone(timezone.utc) >= authorization[1]:
            self._authorized_live_sessions.pop(session_id, None)
            raise ForwardSessionRunnerError("LIVE_PAPER operational authorization session window has expired")

    def record_component_heartbeat(self, *, session_id: str, component: str, heartbeat_id: str,
                                  occurred_at: datetime | None = None,
                                  last_good_event_id: str | None = None,
                                  last_good_event_at: datetime | None = None) -> bool:
        """Accept an explicit component heartbeat; missing producers remain degraded in records()."""
        try:
            self.state_store.state(session_id)
        except (OrderJournalError, ValueError) as exc:
            raise ForwardSessionRunnerError("heartbeat requires a known forward session") from exc
        now = occurred_at or capture_local_time(self.clock, label="component heartbeat time")
        try:
            return self.heartbeats.record(
                session_id=session_id, component=component, heartbeat_id=heartbeat_id,
                occurred_at=now, last_good_event_id=last_good_event_id,
                last_good_event_at=last_good_event_at)
        except ValueError as exc:
            raise ForwardSessionRunnerError(f"component heartbeat rejected: {exc}") from exc
        self.state_store.close()

    def record_position_monitor_sample(self, *, session_id: str, monitor_id: str,
                                       occurred_at: datetime, record: dict[str, Any]) -> bool:
        """Persist a replay-idempotent position-monitor evaluation in session audit evidence."""
        try:
            self.state_store.state(session_id)
        except (OrderJournalError, ValueError) as exc:
            raise ForwardSessionRunnerError("position monitor requires a known forward session") from exc
        if not monitor_id.strip() or record.get("session_id") != session_id:
            raise ForwardSessionRunnerError("position monitor sample identity is invalid")
        try:
            inserted = self.durable.append_audit(session_id=session_id, kind="position_monitor",
                                                 record_id=monitor_id, occurred_at=occurred_at,
                                                 record=record)
            self._con.commit()
            return inserted
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc

    def record_index_signal_lifecycle(self, *, session_id: str, occurred_at: datetime,
                                      record: dict[str, Any]) -> bool:
        """Persist one content-addressed forecast-to-paper lifecycle reconciliation."""
        try:
            self.state_store.state(session_id)
        except (OrderJournalError, ValueError) as exc:
            raise ForwardSessionRunnerError("index signal lifecycle requires a known session") from exc
        required = {"schema", "forecast_id", "forecast_payload_sha256", "state", "reason",
                    "evaluated_at_utc", "decision_id", "instrument_id", "entry_filled_quantity",
                    "exit_filled_quantity", "remaining_quantity", "mark_bid", "mark_event_id",
                    "mark_event_sha256", "evidence_sha256"}
        if (not required.issubset(record) or record.get("schema") != "fb.index-signal-lifecycle.v1"
                or record.get("forecast_id") in (None, "") or record.get("state") not in {
                    "RESEARCH_ONLY", "NO_TRADE", "WATCH", "PAPER_ELIGIBLE", "UNFILLED", "OPEN",
                    "PARTIALLY_EXITED", "CLOSED", "UNPRICED"}
                or record.get("evaluated_at_utc") != occurred_at.astimezone(timezone.utc).isoformat()):
            raise ForwardSessionRunnerError("index signal lifecycle record is malformed or mismatched")
        evidence = {key: value for key, value in record.items() if key != "evidence_sha256"}
        digest = hashlib.sha256(json.dumps(
            evidence, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        if record.get("evidence_sha256") != digest:
            raise ForwardSessionRunnerError("index signal lifecycle evidence hash does not verify")
        record_id = f"{record['forecast_id']}:{digest}"
        try:
            inserted = self.durable.append_audit(
                session_id=session_id, kind="index_signal_lifecycle", record_id=record_id,
                occurred_at=occurred_at, record=record)
            self._con.commit()
            return inserted
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc

    def record_unresolved_exposure(self, *, session_id: str, exposure_type: str,
                                   exposure_key: str, reason: str, occurred_at: datetime,
                                   instrument_id: str | None = None, order_id: str | None = None,
                                   quantity: int | None = None) -> str:
        """Append an unresolved exposure without converting unknown loss to zero P&L."""
        allowed = {"STALE_MARK", "MISSING_EXIT", "NO_CONFIRMABLE_QUOTE", "FILL_AMBIGUITY",
                   "OPEN_RISK_UNKNOWN", "LEDGER_MISMATCH"}
        if exposure_type not in allowed or not exposure_key.strip() or not reason.strip():
            raise ForwardSessionRunnerError("unresolved exposure type, key and reason are required")
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            raise ForwardSessionRunnerError("unresolved exposure timestamp must be timezone aware")
        if quantity is not None and (type(quantity) is not int or quantity == 0):
            raise ForwardSessionRunnerError("unresolved exposure quantity must be a non-zero whole number")
        try:
            self.state_store.state(session_id)
        except (OrderJournalError, ValueError) as exc:
            raise ForwardSessionRunnerError("unresolved exposure requires a known session") from exc
        identity_key = self._sha256({"session_id": session_id, "type": exposure_type,
                                     "exposure_key": exposure_key})
        audit_rows = self.durable.audit_records(session_id)
        prior_exposures = [row["record"] for row in audit_rows
                           if row.get("kind") == "unresolved_exposure" and
                           row["record"].get("identity_key") == identity_key]
        resolved_ids = {row["record"]["exposure_id"] for row in audit_rows
                        if row.get("kind") == "unresolved_exposure_resolution"}
        active = [row for row in prior_exposures if row["exposure_id"] not in resolved_ids]
        if active:
            return active[-1]["exposure_id"]
        occurrence = len(prior_exposures)
        stable_key = self._sha256({"identity_key": identity_key, "occurrence": occurrence})[:32]
        body = {"schema": "fb.forward-unresolved-exposure.v1", "exposure_id": stable_key,
                "identity_key": identity_key,
                "session_id": session_id, "exposure_type": exposure_type,
                "exposure_key": exposure_key, "instrument_id": instrument_id,
                "order_id": order_id, "quantity": quantity, "reason": reason,
                "occurred_at_utc": occurred_at.astimezone(timezone.utc).isoformat(),
                "valuation_inr": None, "loss_inr": None,
                "pnl_status": "UNRECOGNIZED_PENDING_EVIDENCE", "state": "OPEN"}
        try:
            self.durable.append_audit(session_id=session_id, kind="unresolved_exposure",
                                      record_id=stable_key, occurred_at=occurred_at, record=body)
            self._con.commit()
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc
        return stable_key

    def resolve_unresolved_exposure(self, *, session_id: str, exposure_id: str,
                                    evidence_event_id: str, resolution: str,
                                    reason: str, resolved_at: datetime) -> str:
        """Append an exposure resolution linked to evidence already persisted in this session."""
        if not all(value.strip() for value in (exposure_id, evidence_event_id, resolution, reason)):
            raise ForwardSessionRunnerError("exposure resolution requires identity, evidence, type and reason")
        if resolved_at.tzinfo is None or resolved_at.utcoffset() is None:
            raise ForwardSessionRunnerError("exposure resolution timestamp must be timezone aware")
        records = self.records(session_id)
        open_exposures = {row["exposure_id"]: row for row in records["unresolved_exposures"]}
        if exposure_id not in open_exposures:
            raise ForwardSessionRunnerError("cannot resolve an exposure that is not open")
        allowed_resolutions = {
            "STALE_MARK": {"FRESH_MARK", "POSITION_CLOSED"},
            "MISSING_EXIT": {"EXIT_FILLED", "SETTLEMENT_CONFIRMED", "POSITION_CLOSED"},
            "NO_CONFIRMABLE_QUOTE": {"FRESH_MARK", "EXIT_FILLED", "POSITION_CLOSED"},
            "FILL_AMBIGUITY": {"CONFIRMED_FILL", "CONFIRMED_NO_FILL"},
            "OPEN_RISK_UNKNOWN": {"RISK_POLICY_RESTORED", "POSITION_CLOSED"},
            "LEDGER_MISMATCH": {"LEDGER_RECONCILED"},
        }
        exposure = open_exposures[exposure_id]
        if resolution not in allowed_resolutions[exposure["exposure_type"]]:
            raise ForwardSessionRunnerError("resolution type is incompatible with the exposure")
        evidence_sha256: str | None = None
        evidence_event: MarketEvent | None = None
        for event in records["events"]:
            if event.get("event_id") == evidence_event_id:
                fields = {key: event[key] for key in (
                    "event_id", "kind", "venue", "instrument_id", "event_time", "received_at",
                    "available_at", "payload", "source", "sequence", "decision_time", "evidence_id",
                    "source_at", "exchange_at", "published_at", "computed_at",
                ) if key in event}
                evidence_event = MarketEvent.from_dict(fields)
                evidence_sha256 = evidence_event.sha256()
                break
        if evidence_sha256 is None:
            for audit in records["audit_log"]:
                record = audit.get("record", {})
                if (audit.get("record_id") == evidence_event_id or
                        record.get("event_id") == evidence_event_id or
                        record.get("order_event_id") == evidence_event_id):
                    evidence_sha256 = str(audit["record_sha256"])
                    break
        if evidence_sha256 is None:
            for event in records["order_events"]:
                if event.get("event_id") == evidence_event_id:
                    evidence_sha256 = self._sha256(event)
                    break
        if evidence_sha256 is None:
            raise ForwardSessionRunnerError("exposure resolution evidence is not persisted in this session")
        if evidence_event_id in {event["event_id"] for event in records["events"]}:
            persisted_evidence_event = next(event for event in records["events"]
                                            if event["event_id"] == evidence_event_id)
            if datetime.fromisoformat(persisted_evidence_event["available_at"]) > resolved_at.astimezone(
                    timezone.utc):
                raise ForwardSessionRunnerError("resolution cannot precede its evidence availability")
        if resolution == "FRESH_MARK":
            persisted_quote = next((row for row in records["events"]
                                    if row.get("event_id") == evidence_event_id), None)
            if evidence_event is None or executable_quote(evidence_event) is None or persisted_quote is None:
                raise ForwardSessionRunnerError("fresh-mark resolution requires a persisted executable quote")
            if datetime.fromisoformat(persisted_quote["available_at"]) <= datetime.fromisoformat(
                    exposure["occurred_at_utc"]):
                raise ForwardSessionRunnerError("fresh-mark evidence must postdate the unresolved exposure")
        resolution_id = self._sha256({"exposure_id": exposure_id,
                                      "evidence_event_id": evidence_event_id,
                                      "resolution": resolution})[:32]
        for audit in records["audit_log"]:
            prior = audit.get("record", {})
            if audit.get("kind") == "unresolved_exposure_resolution" and \
                    prior.get("resolution_id") == resolution_id:
                return resolution_id
        body = {"schema": "fb.forward-unresolved-exposure-resolution.v1",
                "resolution_id": resolution_id, "session_id": session_id,
                "exposure_id": exposure_id, "evidence_event_id": evidence_event_id,
                "evidence_sha256": evidence_sha256, "resolution": resolution,
                "reason": reason, "resolved_at_utc": resolved_at.astimezone(timezone.utc).isoformat(),
                "state": "RESOLVED"}
        try:
            self.durable.append_audit(session_id=session_id, kind="unresolved_exposure_resolution",
                                      record_id=resolution_id, occurred_at=resolved_at, record=body)
            self._con.commit()
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc
        return resolution_id

    def set_operating_mode(self, *, session_id: str, mode: str | OperatingMode,
                           event_id: str, reason: str, occurred_at: datetime | None = None) -> bool:
        """Persist an explicit pause, degradation, recovery or halt decision."""
        try:
            self.state_store.state(session_id)
            return self.operating_modes.transition(
                session_id, mode, event_id=event_id,
                occurred_at=occurred_at or capture_local_time(self.clock, label="operating mode transition"),
                reason=reason)
        except (ValueError, OperatingModeError) as exc:
            raise ForwardSessionRunnerError(f"operating mode transition rejected: {exc}") from exc

    def _learning_trial_binding(self, config: ForwardRunConfig) -> tuple[str, str] | None:
        """Validate the immutable trial reference pinned in a prospective paper config."""
        trial_id = config.constraints.get("learning_trial_id")
        identity_sha256 = config.constraints.get("learning_trial_identity_sha256")
        if trial_id is None and identity_sha256 is None:
            return None
        if (not isinstance(trial_id, str) or not trial_id.strip()
                or not isinstance(identity_sha256, str) or len(identity_sha256) != 64
                or any(char not in "0123456789abcdef" for char in identity_sha256)):
            raise ForwardSessionRunnerError(
                "learning lifecycle binding requires a trial ID and immutable identity SHA-256")
        if config.mode != "LIVE_PAPER":
            raise ForwardSessionRunnerError("learning lifecycle SHADOW entry requires LIVE_PAPER mode")
        lifecycle = self.learning_lifecycle
        if lifecycle is None:
            raise ForwardSessionRunnerError("paper session names a learning trial but no lifecycle store is configured")
        try:
            body = cast(dict[str, Any], lifecycle.identity(trial_id))
            for field in ("universe", "feature_set", "action_space"):
                values = body.get(field)
                if not isinstance(values, (list, tuple)):
                    raise ForwardSessionRunnerError(f"registered trial {field} must be an array")
                body[field] = tuple(values)
            identity = TrialIdentity(**body)
            if identity.sha256 != identity_sha256:
                raise ForwardSessionRunnerError("paper session trial identity hash differs from lifecycle record")
            if identity.code_sha256 != config.strategy_sha256:
                raise ForwardSessionRunnerError("paper strategy SHA-256 differs from the registered trial code")
            state = lifecycle.status(trial_id)
        except (LearningLifecycleError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ForwardSessionRunnerError):
                raise
            raise ForwardSessionRunnerError(f"paper session learning trial is invalid: {exc}") from exc
        if state not in {"OOS_TESTED", "SHADOW"}:
            raise ForwardSessionRunnerError(
                f"paper SHADOW session requires OOS_TESTED lifecycle state; found {state}")
        return trial_id, identity_sha256

    def _ensure_learning_shadow(self, session_id: str, config: ForwardRunConfig,
                                now: datetime) -> None:
        """Durably enqueue and idempotently project an opened paper session to SHADOW."""
        binding = self._learning_trial_binding(config)
        if binding is None:
            return
        lifecycle = self.learning_lifecycle
        if lifecycle is None:
            raise ForwardSessionRunnerError("paper learning lifecycle store is unavailable")
        trial_id, identity_sha256 = binding
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("learning SHADOW transition requires an open paper session")
        preflight_row = self._con.execute(
            "SELECT event_sha256,available_at FROM runner_events WHERE session_id=? AND event_id=?",
            [session_id, f"{session_id}:preflight"],
        ).fetchone()
        if preflight_row is None:
            raise ForwardSessionRunnerError("learning SHADOW transition requires persisted session preflight")
        current = lifecycle.status(trial_id)
        if current == "OOS_TESTED":
            event_id = f"forward-session:{session_id}:learning-shadow"
            occurred_at = datetime.fromisoformat(preflight_row[1]).astimezone(timezone.utc)
            evidence = {
                "schema": "fb.learning-shadow-session-evidence.v1",
                "session_id": session_id,
                "config_sha256": self.state_store.config_sha256(session_id),
                "preflight_event_sha256": preflight_row[0],
                "trial_id": trial_id,
                "trial_identity_sha256": identity_sha256,
                "occurred_at": occurred_at.isoformat(),
            }
            evidence_sha256 = hashlib.sha256(json.dumps(
                evidence, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")).hexdigest()
            event = {
                "trial_id": trial_id, "state": "SHADOW", "event_id": event_id,
                "actor_id": "forward-session-runner", "actor_type": "PAPER_OPERATOR",
                "reason": "prospective paper session opened with frozen trial identity",
                "evidence_sha256": evidence_sha256, "approval_sha256": None,
                "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
                "session_id": session_id, "config_sha256": self.state_store.config_sha256(session_id),
                "preflight_event_sha256": preflight_row[0],
                "trial_identity_sha256": identity_sha256,
            }
            encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False)
            event_sha256 = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            existing = self._con.execute(
                "SELECT trial_id,event_id,event_json,event_sha256 FROM learning_lifecycle_outbox "
                "WHERE session_id=?", [session_id]).fetchone()
            if existing is None:
                self._con.execute("INSERT INTO learning_lifecycle_outbox "
                    "(session_id,trial_id,event_id,event_json,event_sha256) VALUES (?,?,?,?,?)",
                    [session_id, trial_id, event_id, encoded, event_sha256])
                self._con.commit()
            elif tuple(existing) != (trial_id, event_id, encoded, event_sha256):
                raise ForwardSessionRunnerError("learning SHADOW outbox conflicts with prior session evidence")
        pending = self._con.execute(
            "SELECT trial_id,event_id,event_json,event_sha256 FROM learning_lifecycle_outbox "
            "WHERE session_id=? AND delivered=0", [session_id]).fetchone()
        if pending is None:
            if lifecycle.status(trial_id) != "SHADOW":
                raise ForwardSessionRunnerError("learning lifecycle has not acknowledged the paper SHADOW stage")
            return
        outbox_trial_id, event_id, event_json, event_sha256 = pending
        if hashlib.sha256(event_json.encode("utf-8")).hexdigest() != event_sha256:
            raise ForwardSessionRunnerError("learning SHADOW outbox integrity check failed")
        event = json.loads(event_json)
        if outbox_trial_id != trial_id:
            raise ForwardSessionRunnerError("learning SHADOW outbox trial differs from session binding")
        try:
            lifecycle.advance(
                trial_id, state="SHADOW", event_id=event_id,
                actor_id=event["actor_id"], actor_type=event["actor_type"],
                reason=event["reason"], evidence_sha256=event["evidence_sha256"],
                occurred_at=datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00")),
            )
            lifecycle_event = next(row for row in lifecycle.events(trial_id)
                                   if row["event_id"] == event_id)
        except (LearningLifecycleError, StopIteration, KeyError, ValueError) as exc:
            raise ForwardSessionRunnerError(f"paper learning SHADOW transition failed: {exc}") from exc
        self._con.execute("UPDATE learning_lifecycle_outbox SET delivered=1,lifecycle_event_sha256=? "
                          "WHERE session_id=? AND delivered=0",
                          [lifecycle_event["event_sha256"], session_id])
        self._con.commit()

    def begin(self, session_id: str, config: ForwardRunConfig, *, now: datetime | None = None,
              preflight: dict[str, bool],
              operational_plan: PaperOperationalPlan | None = None) -> SessionState:
        """Create or resume a session, recording every preflight check before opening it."""
        try:
            self.incident_lifecycle.require_strategy_enabled(config.strategy_sha256)
        except IncidentLifecycleError as exc:
            raise ForwardSessionRunnerError(f"paper strategy blocked by incident policy: {exc}") from exc
        if config.mode == "LIVE_PAPER":
            _validate_live_paper_freeze(config)
        self._learning_trial_binding(config)
        try:
            profiles_from_constraints(config.constraints, config.instrument_universe)
        except DataProfileError as exc:
            raise ForwardSessionRunnerError(f"invalid frozen instrument data profiles: {exc}") from exc
        now = now or capture_local_time(self.clock, label="session start")
        operational_ok, operational_record = self._operational_authorization_record(
            session_id, config, now, operational_plan)
        if config.mode == "LIVE_PAPER" and not operational_ok:
            self._authorized_live_sessions.pop(session_id, None)
        elif config.mode == "LIVE_PAPER":
            assert operational_plan is not None
            self._authorized_live_sessions[session_id] = (
                config.sha256(), operational_plan.session_end_utc.astimezone(timezone.utc))
        self.state_store.create(session_id, config, now=now)
        if config.mode == "LIVE_PAPER":
            try:
                self._resolved_cost_schedule(session_id)
            except ForwardSessionRunnerError as exc:
                self.state_store.transition(session_id, SessionState.REJECTED, now=now,
                                            reason=f"frozen cost schedule rejected: {exc}")
                raise
        try:
            self.operating_modes.initialize(session_id, occurred_at=now)
        except OperatingModeError as exc:
            raise ForwardSessionRunnerError(f"operating mode initialization failed: {exc}") from exc
        state = self.state_store.state(session_id)
        if state is SessionState.OPEN and config.mode == "LIVE_PAPER" and not operational_ok:
            reasons = ",".join(operational_record.get("reasons", ()))
            raise ForwardSessionRunnerError(f"LIVE_PAPER operational authorization rejected: {reasons}")
        if state in {SessionState.OPEN, SessionState.REJECTED, SessionState.CLOSED,
                     SessionState.NO_TRADE, SessionState.INCOMPLETE}:
            if state is SessionState.OPEN:
                self._ensure_learning_shadow(session_id, config, now)
            return state
        if not isinstance(preflight, dict) or not preflight:
            raise ForwardSessionRunnerError("preflight must contain explicit checks")
        if any(not isinstance(name, str) or not name.strip() or type(passed) is not bool
               for name, passed in preflight.items()):
            raise ForwardSessionRunnerError("preflight checks need non-empty names and boolean results")
        # A caller may not omit a required gate and thereby turn absence into readiness.
        # Persist the complete fixed set, representing missing checks explicitly as false.
        checks = {**preflight, **{name: preflight.get(name) is True for name in REQUIRED_PREFLIGHT}}
        if config.mode == "LIVE_PAPER":
            checks["paper_operational_authorization"] = operational_ok
        if state is SessionState.PLANNED:
            self.state_store.transition(session_id, SessionState.PREFLIGHT, now=now)
        elif state is not SessionState.PREFLIGHT:
            raise ForwardSessionRunnerError(f"cannot resume preflight from {state.value}")
        record = {"session_id": session_id, "event": "PREFLIGHT", "occurred_at": now.astimezone(timezone.utc).isoformat(),
                  "checks": dict(sorted(checks.items())),
                  "config_sha256": config.sha256(),
                  "operational_authorization": operational_record}
        event_id = f"{session_id}:preflight"
        previous = self._con.execute("SELECT event_json FROM runner_events WHERE session_id=? AND event_id=?",
                                     [session_id, event_id]).fetchone()
        if previous:
            old = json.loads(previous[0])
            if any(old.get(key) != record.get(key) for key in (
                    "session_id", "event", "checks", "config_sha256", "operational_authorization")):
                raise ForwardSessionRunnerError("preflight evidence conflicts with the prior attempt")
        else:
            self._append_record("preflight", session_id, record)
        failed = sorted(name for name, passed in checks.items() if passed is not True)
        if failed:
            self.state_store.transition(session_id, SessionState.REJECTED, now=now,
                                        reason="failed preflight: " + ",".join(failed))
            return SessionState.REJECTED
        self.state_store.transition(session_id, SessionState.OPEN, now=now)
        self._ensure_learning_shadow(session_id, config, now)
        return SessionState.OPEN

    def run_event_loop(self, *, session_id: str, config: ForwardRunConfig,
                       events: Iterable[MarketEvent], session_open_at: datetime,
                       preflight: dict[str, bool], consumer_id: str,
                       on_market_event: Callable[[MarketEvent, "ForwardSessionRunner"], None],
                       evaluate_protective_exits: Callable[[MarketEvent, "ForwardSessionRunner"], None],
                       on_completed_bar: Callable[[MarketEvent, "ForwardSessionRunner"], None] | None = None,
                       venue_calendar: VenueCalendar | None = None, venue: str | None = None,
                       on_close: Callable[["ForwardSessionRunner"], None] | None = None,
                       session_close_at: datetime | None = None,
                       close_complete: bool = False,
                       operational_plan: PaperOperationalPlan | None = None) -> dict[str, Any]:
        """Run one restartable, deterministic session event loop.

        Events are made available one at a time in canonical time/sequence/ID order. The
        market handler runs after durable ingestion; the optional completed-bar handler
        runs only for BAR events explicitly tagged ``complete=True``; the protective-
        exit evaluator then runs for every event (including quotes between strategy bars).
        A durable consumer
        cursor advances only after both handlers return. Handlers must therefore use
        idempotent decision/order IDs: a crash after a handler side effect but before its
        cursor acknowledgement intentionally replays that event.

        Passing ``close_complete=True`` requests closeout after all pending events have
        been handled. Otherwise the session stays open for a later call or supervised
        closeout. A failed handler leaves the session open and the event unacknowledged,
        so a restart can retry it without losing the event.
        """
        if not session_id.strip() or not consumer_id.strip():
            raise ForwardSessionRunnerError("session and event consumer IDs are required")
        if session_open_at.tzinfo is None or session_open_at.utcoffset() is None:
            raise ForwardSessionRunnerError("session open clock must be timezone aware")
        if not callable(on_market_event) or not callable(evaluate_protective_exits):
            raise ForwardSessionRunnerError("market and protective-exit handlers are required")
        try:
            profiles = profiles_from_constraints(config.constraints, config.instrument_universe)
        except DataProfileError as exc:
            raise ForwardSessionRunnerError(f"invalid frozen instrument data profiles: {exc}") from exc
        if profiles is None:
            raise ForwardSessionRunnerError(
                "deterministic event loop requires an explicit data profile for every frozen instrument")
        if on_close is not None and not callable(on_close):
            raise ForwardSessionRunnerError("session close handler must be callable")
        if on_completed_bar is not None and not callable(on_completed_bar):
            raise ForwardSessionRunnerError("completed-bar handler must be callable")
        if on_completed_bar is not None and venue_calendar is None:
            raise ForwardSessionRunnerError("completed-bar forecasts require a sourced venue calendar")
        if venue_calendar is not None:
            if venue is None or not venue.strip():
                raise ForwardSessionRunnerError("venue is required with a sourced session calendar")
        if type(close_complete) is not bool:
            raise ForwardSessionRunnerError("close_complete must be boolean")
        if close_complete and (session_close_at is None or session_close_at.tzinfo is None or
                               session_close_at.utcoffset() is None):
            raise ForwardSessionRunnerError("complete closeout requires an aware session close clock")

        event_batch = list(events)
        if any(not isinstance(event, MarketEvent) for event in event_batch):
            raise ForwardSessionRunnerError("event loop accepts normalized MarketEvent values only")
        if any(event.kind is EventKind.BAR and "complete" in event.payload and
               type(event.payload["complete"]) is not bool for event in event_batch):
            raise ForwardSessionRunnerError("bar complete marker must be boolean")
        ordered = sorted(event_batch, key=lambda event: (
            event.available_at, event.event_time,
            -1 if event.sequence is None else event.sequence, event.event_id))
        if venue_calendar is not None:
            if venue is None:
                raise ForwardSessionRunnerError("venue is required with a sourced session calendar")
            state = self.plan_calendar_day(
                session_id, config, venue=venue, calendar=venue_calendar,
                now=session_open_at, preflight=preflight, operational_plan=operational_plan)
        else:
            self.state_store.create(session_id, config, now=session_open_at)
            state = self.state_store.state(session_id)
            if state is SessionState.PLANNED:
                state = self.begin(session_id, config, now=session_open_at, preflight=preflight,
                                   operational_plan=operational_plan)
            elif config.mode == "LIVE_PAPER" and operational_plan is not None:
                self._require_live_operational_authorization(
                    session_id, config, session_open_at, operational_plan)
        if state is not SessionState.OPEN:
            return {"session_id": session_id, "status": state.value, "processed_event_ids": [],
                    "persisted_event_ids": [], "close_report": None}

        persisted_event_ids: list[str] = []
        processed_event_ids: list[str] = []

        def drain_consumer() -> None:
            def dispatch(handler_name: str, callback: Callable[[MarketEvent, "ForwardSessionRunner"], None],
                         event: MarketEvent, row: dict[str, Any]) -> None:
                recovery = self.recovery.state(session_id, consumer_id, event.event_id, handler_name)
                if recovery and recovery["status"] == "HALTED":
                    current = self.operating_modes.mode(session_id)
                    if current is not OperatingMode.HALTED:
                        self.set_operating_mode(
                            session_id=session_id, mode=OperatingMode.HALTED,
                            event_id=f"handler-halted:{consumer_id}:{event.event_id}:{handler_name}",
                            occurred_at=capture_local_time(self.clock, label="handler circuit breaker"),
                            reason=f"handler retry limit reached: {handler_name}")
                    raise ForwardSessionRunnerError(
                        f"handler circuit breaker is HALTED for {event.event_id}:{handler_name}")
                if recovery and recovery["retry_at"]:
                    retry_at = datetime.fromisoformat(recovery["retry_at"])
                    now = capture_local_time(self.clock, label="handler retry readiness")
                    if now < retry_at:
                        raise ForwardSessionRunnerError(
                            f"handler retry deferred until {retry_at.isoformat()}: {event.event_id}:{handler_name}")
                try:
                    callback(event, self)
                except Exception as exc:
                    constraints = config.constraints
                    attempts = constraints.get("handler_retry_max_attempts", 5)
                    base_ms = constraints.get("handler_retry_base_delay_ms", 250)
                    cap_ms = constraints.get("handler_retry_cap_delay_ms", 5_000)
                    if any(type(value) is not int or value < 0
                           for value in (attempts, base_ms, cap_ms)) or attempts < 1 or cap_ms < base_ms:
                        raise ForwardSessionRunnerError("invalid bounded handler retry policy") from exc
                    occurred = capture_local_time(self.clock, label="handler failure")
                    try:
                        failure = self.recovery.record_failure(
                            session_id=session_id, consumer_id=consumer_id, event_id=event.event_id,
                            handler=handler_name, occurred_at=occurred, error=exc,
                            max_attempts=attempts, base_delay=timedelta(milliseconds=base_ms),
                            max_delay=timedelta(milliseconds=cap_ms))
                        current = self.operating_modes.mode(session_id)
                        target = (OperatingMode.HALTED if failure["status"] == "HALTED"
                                  else OperatingMode.DEGRADED)
                        if current is not target and current is not OperatingMode.HALTED:
                            self.set_operating_mode(
                                session_id=session_id, mode=target,
                                event_id=f"handler-{target.value.lower()}:{consumer_id}:{event.event_id}:{handler_name}",
                                occurred_at=occurred,
                                reason=f"event handler failed: {handler_name}:{type(exc).__name__}")
                        if failure["alert_created"]:
                            log.error("event handler failure session=%s consumer=%s event=%s handler=%s "
                                      "attempt=%s status=%s error=%s: %s", session_id, consumer_id,
                                      event.event_id, handler_name, failure["attempt"], failure["status"],
                                      type(exc).__name__, str(exc)[:500])
                    except RecoveryLedgerError as ledger_error:
                        raise ForwardSessionRunnerError(f"handler recovery ledger failed: {ledger_error}") from exc
                    raise
                else:
                    self.recovery.record_success(
                        session_id=session_id, consumer_id=consumer_id, event_id=event.event_id,
                        handler=handler_name, occurred_at=capture_local_time(self.clock, label="handler success"))

            while pending := self.read_events_after(session_id, consumer_id, limit=1):
                row = pending[0]
                event = MarketEvent.from_dict(row["event"])
                if (event.kind is EventKind.BAR and event.payload.get("complete") is True and
                        on_completed_bar is not None):
                    if venue_calendar is None:
                        raise ForwardSessionRunnerError("completed-bar forecasts require a sourced venue calendar")
                    opens, closes = venue_calendar.session_bounds_utc(event.venue, config.exchange_date)
                    _validate_completed_bar(event, opens, closes)
                dispatch("market", on_market_event, event, row)
                # Forecast cadence is bar-driven and separate from the position monitor.
                # Missing or false completion evidence fails closed for forecasting.
                if (event.kind is EventKind.BAR and event.payload.get("complete") is True and
                        on_completed_bar is not None):
                    dispatch("completed_bar", on_completed_bar, event, row)
                # This is deliberately independent of forecast cadence: every source
                # event gives the position monitor a chance to evaluate protective exits.
                dispatch("protective_exits", evaluate_protective_exits, event, row)
                cursor = self.event_cursor(session_id, consumer_id)
                self.acknowledge_event_offset(
                    session_id, consumer_id, expected_offset=(cursor or {}).get("event_offset", 0),
                    through_offset=row["offset"], event_ids=(row["event_id"],),
                    now=datetime.fromisoformat(row["ingested_at"]))
                processed_event_ids.append(row["event_id"])

        # Retry the durable unacknowledged prefix before admitting newer events. This
        # prevents callbacks from seeing later events in the session ledger.
        drain_consumer()
        for event in ordered:
            if (event.kind is EventKind.BAR and event.payload.get("complete") is True and
                    on_completed_bar is not None):
                if venue_calendar is None:
                    raise ForwardSessionRunnerError("completed-bar forecasts require a sourced venue calendar")
                opens, closes = venue_calendar.session_bounds_utc(event.venue, config.exchange_date)
                _validate_completed_bar(event, opens, closes)
            result = self.ingest(session_id, config, [event])
            if result["persisted"]:
                persisted_event_ids.append(event.event_id)
            drain_consumer()

        close_report = None
        if close_complete:
            if on_close is not None:
                on_close(self)
            close_report = self.close_session(session_id, complete=True, now=session_close_at)
        return {"session_id": session_id,
                "status": close_report["status"] if close_report else SessionState.OPEN.value,
                "persisted_event_ids": persisted_event_ids,
                "processed_event_ids": processed_event_ids,
                "close_report": close_report}

    def plan_calendar_day(self, session_id: str, config: ForwardRunConfig, *, venue: str,
                          calendar: VenueCalendar, now: datetime, preflight: dict[str, bool],
                          supported_session_types: frozenset[str] = frozenset({"NORMAL"}),
                          operational_plan: PaperOperationalPlan | None = None) -> SessionState:
        """Turn a source-covered venue date into an open session, NO_TRADE, or INCOMPLETE."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ForwardSessionRunnerError("calendar planning clock must be timezone aware")
        try:
            calendar.is_session(venue, calendar.source_as_of)  # validates the venue contract and calendar horizon
        except ValueError as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc
        self.state_store.create(session_id, config, now=now)
        try:
            self.operating_modes.initialize(session_id, occurred_at=now)
        except OperatingModeError as exc:
            raise ForwardSessionRunnerError(f"operating mode initialization failed: {exc}") from exc
        state = self.state_store.state(session_id)
        calendar_digest = calendar.sha256()
        if state is not SessionState.PLANNED:
            prior = self._con.execute("SELECT event_json FROM runner_events "
                                      "WHERE session_id=? AND kind='calendar_plan'", [session_id]).fetchone()
            if prior is None or json.loads(prior[0]).get("calendar_sha256") != calendar_digest:
                raise ForwardSessionRunnerError("session already has state without matching calendar-plan evidence")
            return state
        if config.exchange_date > calendar.source_as_of:
            body = {"session_id": session_id, "event": "CALENDAR_PLAN", "outcome": "INCOMPLETE",
                    "exchange_date": config.exchange_date.isoformat(), "venue": venue,
                    "calendar_sha256": calendar_digest, "source_as_of": calendar.source_as_of.isoformat(),
                    "occurred_at": now.astimezone(timezone.utc).isoformat(),
                    "reason": "official session calendar does not cover the requested date"}
            self._append_record("calendar_plan", session_id, body)
            self.state_store.transition(session_id, SessionState.INCOMPLETE, now=now,
                                        reason=body["reason"])
            return SessionState.INCOMPLETE
        market_session = calendar.sessions.get((venue, config.exchange_date))
        if market_session is None:
            body = {"session_id": session_id, "event": "CALENDAR_PLAN", "outcome": "NO_TRADE",
                    "exchange_date": config.exchange_date.isoformat(), "venue": venue,
                    "calendar_sha256": calendar_digest, "source_as_of": calendar.source_as_of.isoformat(),
                    "occurred_at": now.astimezone(timezone.utc).isoformat(),
                    "reason": "no venue session appears in the source-covered calendar"}
            self._append_record("calendar_plan", session_id, body)
            self.state_store.transition(session_id, SessionState.NO_TRADE, now=now,
                                        reason=body["reason"])
            return SessionState.NO_TRADE
        session_type = market_session.session_type.strip().upper()
        opens, closes = calendar.session_bounds_utc(venue, config.exchange_date)
        supported = {value.strip().upper() for value in supported_session_types}
        body = {"session_id": session_id, "event": "CALENDAR_PLAN",
                "outcome": "OPEN" if session_type in supported else "NO_TRADE",
                "exchange_date": config.exchange_date.isoformat(), "venue": venue,
                "session_type": session_type, "opens_at": opens.isoformat(), "closes_at": closes.isoformat(),
                "calendar_sha256": calendar_digest, "source_sha256": market_session.source_sha256,
                "source_ref": market_session.source_ref,
                "occurred_at": now.astimezone(timezone.utc).isoformat()}
        self._append_record("calendar_plan", session_id, body)
        if session_type not in supported:
            self.state_store.transition(session_id, SessionState.NO_TRADE, now=now,
                                        reason=f"unsupported venue session type {session_type}")
            return SessionState.NO_TRADE
        return self.begin(session_id, config, now=now, preflight=preflight,
                          operational_plan=operational_plan)

    def resume(self, session_id: str, *, now: datetime | None = None,
               operational_plan: PaperOperationalPlan | None = None) -> dict[str, Any]:
        """Reopen durable session context after a process restart without replaying side effects."""
        now = now or capture_local_time(self.clock, label="session resume")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ForwardSessionRunnerError("session resume clock must be timezone aware")
        config = self.state_store.config(session_id)
        if self.state_store.config_sha256(session_id) != config.sha256():
            raise ForwardSessionRunnerError("stored session configuration hash does not match its contents")
        state = self.state_store.state(session_id)
        if config.mode == "LIVE_PAPER" and state in {SessionState.PREFLIGHT, SessionState.OPEN}:
            self._require_live_operational_authorization(session_id, config, now, operational_plan)
        records = self.records(session_id)
        if state is SessionState.PREFLIGHT:
            preflight = next((item.get("checks") for item in records["lifecycle"]
                              if item.get("event") == "PREFLIGHT"), None)
            if not isinstance(preflight, dict) or not preflight:
                raise ForwardSessionRunnerError("cannot resume PREFLIGHT without durable preflight checks")
            state = self.begin(session_id, config, preflight=preflight,
                               operational_plan=operational_plan)
        elif state is SessionState.DRAINING:
            try:
                self.close_session(session_id, complete=True, now=now)
            except ForwardSessionRunnerError as exc:
                # An unresolved or incomplete close becomes durable INCOMPLETE, never an inferred success.
                self.close_session(session_id, complete=False, now=now,
                                   reason=f"restart recovery could not attest a complete close: {exc}")
            state = self.state_store.state(session_id)
        elif state is SessionState.OPEN:
            plan = next((item for item in records["lifecycle"]
                         if item.get("event") == "CALENDAR_PLAN" and item.get("outcome") == "OPEN"), None)
            if plan and datetime.fromisoformat(plan["closes_at"]) <= now.astimezone(timezone.utc):
                self.close_session(
                    session_id, complete=False, now=now,
                    reason="process resumed after the sourced venue close without a durable session close",
                )
                state = self.state_store.state(session_id)

        unknown = [row[0] for row in self._con.execute(
            "SELECT key FROM outbox WHERE state IN ('PENDING','UNKNOWN') AND key LIKE ? ORDER BY key",
            [f"paper:{session_id}:%"]).fetchall()]
        key_prefix = f"paper:{session_id}:"
        for key in unknown:
            order_id = key[len(key_prefix):]
            intent = self._con.execute("SELECT request_json FROM paper_intents "
                                       "WHERE session_id=? AND order_id=?",
                                       [session_id, order_id]).fetchone()
            if intent is None:
                raise ForwardSessionRunnerError("unresolved paper outbox key has no durable intent")
            request = json.loads(intent[0])
            self._ensure_paper_order_submitted(
                session_id=session_id, order_id=order_id, quantity=int(request["quantity"]),
                occurred_at=datetime.fromisoformat(request["simulated_at"]))
            order_ref = f"{session_id}::{order_id}"
            history = self.order_journal.replay(order_ref)
            if history[-1]["state"] not in {"UNKNOWN", "TIMED_OUT"}:
                if history[-1]["state"] in {"FILLED", "CANCELED", "REJECTED", "MISSED", "EXPIRED"}:
                    raise ForwardSessionRunnerError("unknown outbox conflicts with terminal order evidence")
                self._append_paper_order_event(
                    session_id=session_id, order_id=order_id, state="UNKNOWN", occurred_at=now,
                    quantity=int(request["quantity"]), filled_quantity=0,
                    accounting={"source": "RESTARTED_DURABLE_OUTBOX", "outcome": "UNKNOWN"})
        if unknown:
            self._con.commit()
        dispatched = [row[0] for row in self._con.execute(
            "SELECT key FROM outbox WHERE state='DISPATCHED' AND key LIKE ? ORDER BY key",
            [f"paper:{session_id}:%"]).fetchall()]
        for key in dispatched:
            order_id = key[len(key_prefix):]
            receipt = self._con.execute("SELECT receipt_sha256, receipt_json FROM paper_execution_receipts "
                                        "WHERE session_id=? AND order_id=?", [session_id, order_id]).fetchone()
            if receipt is None:
                raise ForwardSessionRunnerError("dispatched paper outbox has no durable execution receipt")
            body = json.loads(receipt[1])
            order_ref = f"{session_id}::{order_id}"
            history = self.order_journal.replay(order_ref)
            if not history or history[-1]["state"] == "CREATED":
                intent = self._con.execute("SELECT request_json FROM paper_intents "
                                            "WHERE session_id=? AND order_id=?",
                                            [session_id, order_id]).fetchone()
                if intent is None:
                    raise ForwardSessionRunnerError("dispatched paper order has no durable intent")
                request = json.loads(intent[0])
                self._ensure_paper_order_submitted(
                    session_id=session_id, order_id=order_id, quantity=int(request["quantity"]),
                    occurred_at=datetime.fromisoformat(request["simulated_at"]))
                history = self.order_journal.replay(order_ref)
            if history[-1]["state"] in {"SUBMITTED", "ACCEPTED", "WORKING", "UNKNOWN", "TIMED_OUT"}:
                self._append_paper_receipt_outcome(
                    session_id=session_id, order_id=order_id, receipt=body, receipt_sha256=receipt[0],
                    occurred_at=datetime.fromisoformat(body["simulated_at"]),
                    reconciled_by="DURABLE_OUTBOX_DISPATCHED")
            elif (history[-1]["state"] != body["status"]
                  or history[-1]["filled_quantity"] != body["filled_quantity"]):
                raise ForwardSessionRunnerError("dispatched receipt conflicts with terminal order journal state")
            # Repair a crash after order-receipt persistence but before the canonical
            # position event was attached to the still-active account reservation.
            self._record_canonical_paper_fill(
                config=config, session_id=session_id, order_id=order_id,
                receipt=body, receipt_sha256=str(receipt[0]))
        if dispatched:
            self._con.commit()
        records = self.records(session_id)
        return {"session_id": session_id, "state": state.value,
                "config_sha256": config.sha256(), "records": self.records(session_id),
                "unresolved_paper_outbox_keys": unknown,
                "manual_reconciliation_required": bool(unknown),
                "physical_orders_enabled": False}

    def supervise_open_sessions(self, *, now: datetime | None = None,
                                max_feed_silence: timedelta = timedelta(seconds=90)) -> list[dict[str, Any]]:
        """Sweep OPEN sessions and durably fail closed on missing calendar, stale feed, or missed close."""
        now = now or capture_local_time(self.clock, label="session supervisor clock")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ForwardSessionRunnerError("session supervisor clock must be timezone aware")
        if max_feed_silence <= timedelta(0):
            raise ForwardSessionRunnerError("maximum feed silence must be positive")
        results: list[dict[str, Any]] = []
        for session_id in self.state_store.session_ids():
            if self.state_store.state(session_id) is not SessionState.OPEN:
                continue
            plan_row = self._con.execute(
                "SELECT event_json FROM runner_events WHERE session_id=? AND kind='calendar_plan'",
                [session_id]).fetchone()
            reason: str | None = None
            stale_seconds: float | None = None
            if plan_row is None:
                reason = "supervisor cannot verify feed or close because sourced venue calendar plan is missing"
            else:
                plan = json.loads(plan_row[0])
                if plan.get("outcome") != "OPEN" or not plan.get("opens_at") or not plan.get("closes_at"):
                    reason = "supervisor found an OPEN state without supported sourced venue bounds"
                else:
                    utc_now = now.astimezone(timezone.utc)
                    opens_at = datetime.fromisoformat(plan["opens_at"])
                    closes_at = datetime.fromisoformat(plan["closes_at"])
                    if utc_now >= closes_at:
                        reason = "supervisor observed the sourced venue close without a durable session close"
                    elif utc_now >= opens_at:
                        latest = self._con.execute(
                            "SELECT MAX(available_at) FROM runner_events WHERE session_id=? "
                            "AND kind NOT IN ('preflight','calendar_plan')", [session_id]).fetchone()[0]
                        last_observed = datetime.fromisoformat(latest) if latest else opens_at
                        stale = utc_now - last_observed
                        stale_seconds = stale.total_seconds()
                        if stale < timedelta(0):
                            raise ForwardSessionRunnerError("supervisor clock precedes latest available market event")
                        if stale >= max_feed_silence:
                            reason = (f"market feed silent for {stale_seconds:.3f}s; "
                                      f"limit is {max_feed_silence.total_seconds():.3f}s")
            if reason is not None:
                report = self.close_session(session_id, complete=False, now=now, reason=reason)
                results.append({"session_id": session_id, "state": report["status"],
                                "reason": reason, "stale_seconds": stale_seconds})
            else:
                results.append({"session_id": session_id, "state": SessionState.OPEN.value,
                                "reason": None, "stale_seconds": stale_seconds})
        return results

    def ingest(self, session_id: str, config: ForwardRunConfig,
               events: Iterable[MarketEvent], *,
               ingest_metadata: dict[str, tuple[datetime, str]] | None = None) -> dict[str, int]:
        """Durably accept normalized source events available during the frozen session."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("market events are accepted only in an OPEN session")
        if config.sha256() != self.state_store.config_sha256(session_id):
            raise ForwardSessionRunnerError("ingest config differs from the frozen session configuration")
        expected = set(config.instrument_universe)
        counts = {"received": 0, "persisted": 0, "duplicate": 0}
        batch = list(events)
        try:
            profiles = profiles_from_constraints(config.constraints, config.instrument_universe)
        except DataProfileError as exc:
            raise ForwardSessionRunnerError(f"invalid frozen instrument data profiles: {exc}") from exc
        persisted_events: list[tuple[MarketEvent, datetime]] = []
        self._con.execute("SAVEPOINT ingest_batch")
        try:
            for event in batch:
                counts["received"] += 1
                if event.instrument_id not in expected:
                    raise ForwardSessionRunnerError("event instrument is outside frozen universe")
                if profiles is not None:
                    try:
                        validate_profile_event(profiles[event.instrument_id], event)
                    except DataProfileError as exc:
                        raise ForwardSessionRunnerError(f"instrument data profile rejected event: {exc}") from exc
                permission_evidence: dict[str, Any] | None = None
                if event.source in {"FIXTURE", "SYNTHETIC_FIXTURE"}:
                    if config.constraints.get("allow_synthetic_fixture_events") is not True:
                        raise ForwardSessionRunnerError(
                            "fixture market events require an explicit frozen synthetic-fixture session constraint")
                else:
                    permission_use = (DataUse.PROSPECTIVE_PAPER_CAPTURE
                                      if config.mode == "LIVE_PAPER" else DataUse.PAPER_SIMULATION)
                    permission_rows = config.constraints.get("data_permissions", [])
                    matching = [row for row in permission_rows if isinstance(row, dict)
                                and row.get("source_id") == event.source
                                and row.get("use") == permission_use.value]
                    if len(matching) != 1:
                        raise ForwardSessionRunnerError(
                            f"market data rights are unknown for source {event.source!r} and "
                            f"{permission_use.value.lower()}; forward executable paper testing is blocked")
                    try:
                        permission = DataPermission.from_dict(matching[0])
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ForwardSessionRunnerError(f"invalid market data permission: {exc}") from exc
                    local_date = event.available_at.astimezone(IST).date()
                    if not permission.allows(source_id=event.source, use=permission_use, on=local_date):
                        raise ForwardSessionRunnerError(
                            f"market data permission does not allow {permission_use.value.lower()} "
                            f"for {event.source!r}; forward executable paper testing is blocked")
                    permission_evidence = dict(matching[0])
                if event.event_time.astimezone(IST).date() != config.exchange_date:
                    raise ForwardSessionRunnerError("event exchange date differs from frozen session date")
                if event.available_at < event.received_at:
                    raise ForwardSessionRunnerError("event availability cannot precede local receipt")
                calendar_plan = self._con.execute(
                    "SELECT event_json FROM runner_events WHERE session_id=? AND kind='calendar_plan'",
                    [session_id]).fetchone()
                if calendar_plan:
                    planned = json.loads(calendar_plan[0])
                    if planned.get("outcome") == "OPEN":
                        event_time = event.event_time.astimezone(timezone.utc)
                        if (event_time < datetime.fromisoformat(planned["opens_at"]) or
                                event_time >= datetime.fromisoformat(planned["closes_at"])):
                            raise ForwardSessionRunnerError("event exchange time is outside the sourced venue session")
                payload = event.as_dict()
                canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                old = self._con.execute("SELECT event_sha256 FROM runner_events WHERE session_id=? AND event_id=?",
                                        [session_id, event.event_id]).fetchone()
                if old:
                    if old[0] != digest:
                        raise ForwardSessionRunnerError("event ID reused with conflicting content")
                    counts["duplicate"] += 1
                    continue
                metadata = (ingest_metadata or {}).get(event.event_id)
                if metadata is None:
                    ingested_at = capture_local_time(self.clock, label="event ingest timestamp")
                    ingest_source = "SESSION_RUNNER_CLOCK"
                else:
                    ingested_at, ingest_source = metadata
                if ingested_at.tzinfo is None or ingested_at.utcoffset() is None:
                    raise ForwardSessionRunnerError("event ingest timestamp must be timezone aware")
                if not ingest_source.strip():
                    raise ForwardSessionRunnerError("event ingest clock source is required")
                ingested_at = ingested_at.astimezone(timezone.utc)
                if ingested_at < event.available_at:
                    raise ForwardSessionRunnerError("event ingest time cannot precede availability")
                self._con.execute("""INSERT INTO runner_events (
                                    session_id, event_id, kind, available_at, ingested_at,
                                    ingest_clock_source, event_sha256, event_json)
                                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                                  [session_id, event.event_id, event.kind.value,
                                   event.available_at.astimezone(timezone.utc).isoformat(),
                                   ingested_at.isoformat(), ingest_source, digest, canonical])
                self._append_audit("market_event", session_id, event.event_id, ingested_at,
                                   {"event": payload, "event_sha256": digest,
                                    "ingested_at": ingested_at.isoformat(),
                                    "ingest_clock_source": ingest_source,
                                    "data_permission": permission_evidence,
                                    "provenance": self.provenance})
                counts["persisted"] += 1
                persisted_events.append((event, ingested_at))
        except (OrderJournalError, ValueError) as exc:
            self._con.execute("ROLLBACK TO ingest_batch")
            self._con.execute("RELEASE ingest_batch")
            self._con.rollback()
            self._record_data_rejection(session_id, "ingest_batch", str(exc), batch)
            raise
        self._con.execute("RELEASE ingest_batch")
        self._con.commit()
        batch_ingested_at = max((ingested_at for _, ingested_at in persisted_events), default=None)
        usable = [(event, ingested_at) for event, ingested_at in persisted_events
                  if event.kind in {EventKind.QUOTE, EventKind.TICK}]
        if usable:
            if batch_ingested_at is None:
                raise ForwardSessionRunnerError("persisted quote lacks its ingest clock")
            latest, _ = max(usable, key=lambda row: (row[0].available_at, row[0].event_id))
            prior_heartbeat = self.heartbeats.last_heartbeat_at(session_id, "quote_feed")
            quote_heartbeat_at = max(batch_ingested_at, prior_heartbeat) if prior_heartbeat else batch_ingested_at
            heartbeat_suffix = quote_heartbeat_at.isoformat()
            self.record_component_heartbeat(
                session_id=session_id, component="quote_feed",
                heartbeat_id=f"quote:{latest.event_id}:{heartbeat_suffix}", occurred_at=quote_heartbeat_at,
                last_good_event_id=latest.event_id, last_good_event_at=latest.available_at)
            self.record_component_heartbeat(
                session_id=session_id, component="ledger_writer",
                heartbeat_id=f"ledger:{latest.event_id}:{heartbeat_suffix}", occurred_at=quote_heartbeat_at,
                last_good_event_id=latest.event_id, last_good_event_at=latest.available_at)
        bars = [(event, ingested_at) for event, ingested_at in persisted_events
                if event.kind is EventKind.BAR]
        if bars:
            if batch_ingested_at is None:
                raise ForwardSessionRunnerError("persisted bar lacks its ingest clock")
            latest_bar, _ = max(bars, key=lambda row: (row[0].available_at, row[0].event_id))
            prior_heartbeat = self.heartbeats.last_heartbeat_at(session_id, "completed_bars")
            bar_heartbeat_at = max(batch_ingested_at, prior_heartbeat) if prior_heartbeat else batch_ingested_at
            self.record_component_heartbeat(
                session_id=session_id, component="completed_bars",
                heartbeat_id=f"bar:{latest_bar.event_id}:{bar_heartbeat_at.isoformat()}",
                occurred_at=bar_heartbeat_at,
                last_good_event_id=latest_bar.event_id, last_good_event_at=latest_bar.available_at)
        return counts

    def ingest_kite_archive(self, session_id: str, config: ForwardRunConfig,
                             archive: QuoteArchive) -> dict[str, int]:
        """Actual-market adapter: read only archived Kite events, then use the canonical ingest path."""
        events = archive.events_for_session(config.exchange_date, source="KITE_CONNECT_READ_ONLY")
        metadata = {}
        for event in events:
            ingested_at = archive.ingest_time(event.event_id)
            metadata[event.event_id] = (
                (ingested_at, "QUOTE_ARCHIVE") if ingested_at is not None else
                (capture_local_time(self.clock, label="legacy event import timestamp"),
                 "LEGACY_ARCHIVE_IMPORT"))
        return self.ingest(session_id, config, events, ingest_metadata=metadata)

    def compare_archive_windows(self, archive: QuoteArchive, *, venue: str, instrument_id: str,
                                reference_start: datetime, reference_end: datetime,
                                current_start: datetime, current_end: datetime, as_of: datetime,
                                expected_reference_quotes: int, expected_current_quotes: int,
                                max_transport_lag: timedelta,
                                thresholds: DistributionThresholds = DistributionThresholds()) -> dict[str, Any]:
        """Produce an evidence-ready price-regime/feed-distribution comparison for a paper session.

        This diagnostic is intentionally separate from order generation: it reports data
        health and price regime independently and cannot create a trade or pass a risk gate.
        """
        if current_end - current_start != reference_end - reference_start:
            raise ForwardSessionRunnerError("reference and current windows must have equal duration")
        try:
            reference_price = archive.price_window(start=reference_start, end=reference_end, as_of=as_of,
                                                   venue=venue, instrument_id=instrument_id)
            current_price = archive.price_window(start=current_start, end=current_end, as_of=as_of,
                                                 venue=venue, instrument_id=instrument_id)
            reference_provider = archive.provider_window(
                start=reference_start, end=reference_end, as_of=as_of,
                expected_quote_observations=expected_reference_quotes,
                max_transport_lag=max_transport_lag)
            current_provider = archive.provider_window(
                start=current_start, end=current_end, as_of=as_of,
                expected_quote_observations=expected_current_quotes,
                max_transport_lag=max_transport_lag)
            comparison = compare_windows(reference_price, current_price, reference_provider,
                                         current_provider, thresholds=thresholds)
        except (ValueError, TypeError) as exc:
            raise ForwardSessionRunnerError(f"archive window comparison failed: {exc}") from exc
        return {
            "schema": "fb.price_provider_distribution_comparison.v1",
            "venue": venue.upper(), "instrument_id": instrument_id,
            "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "reference": {"start": reference_start.astimezone(timezone.utc).isoformat(),
                          "end": reference_end.astimezone(timezone.utc).isoformat(),
                          "price_observations": reference_price.observations,
                          "realized_volatility": reference_price.realized_volatility,
                          "net_return": reference_price.net_return,
                          "provider_observations": reference_provider.observations,
                          "quote_coverage": reference_provider.quote_coverage,
                          "stale_fraction": reference_provider.stale_fraction,
                          "out_of_order_fraction": reference_provider.out_of_order_fraction,
                          "missing_payload_fraction": reference_provider.missing_payload_fraction,
                          "source_mix": dict(reference_provider.source_mix),
                          "schema_sha256": reference_provider.schema_sha256},
            "current": {"start": current_start.astimezone(timezone.utc).isoformat(),
                        "end": current_end.astimezone(timezone.utc).isoformat(),
                        "price_observations": current_price.observations,
                        "realized_volatility": current_price.realized_volatility,
                        "net_return": current_price.net_return,
                        "provider_observations": current_provider.observations,
                        "quote_coverage": current_provider.quote_coverage,
                        "stale_fraction": current_provider.stale_fraction,
                        "out_of_order_fraction": current_provider.out_of_order_fraction,
                        "missing_payload_fraction": current_provider.missing_payload_fraction,
                        "source_mix": dict(current_provider.source_mix),
                        "schema_sha256": current_provider.schema_sha256},
            "comparison": {"price_regime_shift": comparison.price_regime_shift,
                           "provider_distribution_shift": comparison.provider_distribution_shift,
                           "price_reasons": list(comparison.price_reasons),
                           "provider_reasons": list(comparison.provider_reasons),
                           "source_mix_total_variation": comparison.source_mix_total_variation,
                           "status": comparison.status},
            "trading_action": "NONE_DIAGNOSTIC_ONLY",
        }

    def decide(self, *, session_id: str, strategy_id: str, decision_id: str,
               outcome: str, input_event_ids: tuple[str, ...], decided_at: datetime | None = None,
               reason_codes: tuple[str, ...] = (), payload: dict[str, Any] | None = None,
               feature_ready_at: datetime | None = None, feature_started_at: datetime | None = None,
               model_inference_started_at: datetime | None = None,
               model_inference_completed_at: datetime | None = None) -> bool:
        """Record a decision only when every referenced source event was already available."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("decisions are accepted only in an OPEN session")
        if not all(value.strip() for value in (strategy_id, decision_id)):
            raise ForwardSessionRunnerError("strategy and decision IDs are required")
        if outcome not in {"TRADE", "CLOSE_POSITION", "NO_TRADE", "WITHHELD", "NO_SIGNAL", "DATA_UNUSABLE"}:
            raise ForwardSessionRunnerError("unsupported forward decision outcome")
        decided_at = decided_at or capture_local_time(self.clock, label="decision timestamp")
        if decided_at.tzinfo is None or decided_at.utcoffset() is None:
            raise ForwardSessionRunnerError("decision time must be timezone aware")
        if outcome != "TRADE" and not reason_codes:
            raise ForwardSessionRunnerError("non-trade decision requires a reason code")
        config = self.state_store.config(session_id)
        if outcome == "TRADE":
            self._require_live_session_latch(session_id, config, decided_at)
        decision_payload = payload or {}
        if not isinstance(decision_payload, dict):
            raise ForwardSessionRunnerError("decision payload must be an object")
        if outcome == "CLOSE_POSITION":
            exit_reason = decision_payload.get("exit_reason")
            adapter = decision_payload.get("adapter")
            if adapter == "paper-book-horizon-v1":
                close_quantity = decision_payload.get("shares")
                close_reasons = {"STOP", "TIME", "FORCED_LIQUIDATION"}
                expected_decision_id = f"paper-book-exit:{decision_payload.get('signal_id')}:{session_id}"
                expected_reason = ("FORCED_LIQUIDATION" if exit_reason == "FORCED_LIQUIDATION"
                                   else f"POSITION_EXIT_{exit_reason}")
                valid_unit = True
            elif adapter == "index-option-position-v1":
                close_quantity = decision_payload.get("position_quantity")
                close_reasons = {"STOP", "TAKE_PROFIT", "TIME", "EXPIRY", "INVALIDATION"}
                expected_decision_id = (f"index-option-exit:{decision_payload.get('position_id')}:{session_id}:"
                                        f"{decision_payload.get('trigger_event_id')}")
                expected_reason = f"OPTION_POSITION_EXIT_{exit_reason}"
                valid_unit = (decision_payload.get("quantity_unit") == "OPTION_CONTRACTS"
                              and type(decision_payload.get("lot_size")) is int
                              and decision_payload.get("lot_size", 0) > 0
                              and type(close_quantity) is int
                              and close_quantity % decision_payload.get("lot_size", 1) == 0
                              and re.fullmatch(r"[0-9a-f]{64}", str(
                                  decision_payload.get("exit_policy_sha256", ""))) is not None)
            else:
                close_quantity = None
                close_reasons = set()
                expected_decision_id = ""
                expected_reason = ""
                valid_unit = False
            required_close_fields = (
                ("signal_id", "instrument_id", "exit_reason")
                if adapter == "paper-book-horizon-v1" else
                ("signal_id", "position_id", "instrument_id", "position_quantity", "quantity_unit",
                 "lot_size", "exit_policy_sha256", "trigger_event_id", "exit_reason")
            )
            if (adapter not in {"paper-book-horizon-v1", "index-option-position-v1"}
                    or decision_payload.get("side") != "SELL"
                    or any(decision_payload.get(key) in (None, "") for key in required_close_fields)
                    or type(close_quantity) is not int or close_quantity < 1 or not valid_unit
                    or exit_reason not in close_reasons or decision_id != expected_decision_id
                    or (adapter == "index-option-position-v1" and
                        decision_payload.get("signal_id") != decision_payload.get("position_id"))
                    or tuple(sorted(set(reason_codes))) != (expected_reason,)):
                raise ForwardSessionRunnerError(
                    "CLOSE_POSITION requires a valid frozen position identity, SELL quantity/unit and exit reason"
                )
        raw_forecast = decision_payload.get("expected_value_forecast")
        is_candidate = outcome == "TRADE" or isinstance(decision_payload.get("candidate_intent"), dict)
        forecast = None
        if raw_forecast is not None:
            forecast = _validate_expected_value_forecast(raw_forecast, decision_at=decided_at)
        if config.mode == "LIVE_PAPER" and is_candidate and forecast is None:
            raise ForwardSessionRunnerError("LIVE_PAPER candidates require a pre-entry expected-value forecast")
        if forecast is not None and config.constraints.get("cost_schedule") is not None:
            expected_cost_sha = self._resolved_cost_schedule(session_id).digest()
            if forecast["cost_model_sha256"] != expected_cost_sha:
                raise ForwardSessionRunnerError("expected-value forecast cost hash differs from frozen session costs")
        if not input_event_ids and outcome != "DATA_UNUSABLE":
            raise ForwardSessionRunnerError("decision must reference at least one source event")
        unique_ids = tuple(sorted(set(input_event_ids)))
        if len(unique_ids) != len(input_event_ids):
            raise ForwardSessionRunnerError("decision input event IDs must be unique")
        rows = self._con.execute(
            f"SELECT event_id, kind, available_at, event_json FROM runner_events WHERE session_id=? "
            f"AND kind NOT IN ('preflight','calendar_plan') AND event_id IN ({','.join('?' for _ in unique_ids)})",
            [session_id, *unique_ids]).fetchall() if unique_ids else []
        if len(rows) != len(unique_ids):
            raise ForwardSessionRunnerError("decision references an event absent from this session")
        clock = decided_at.astimezone(timezone.utc)
        if any(datetime.fromisoformat(available) > clock for _, _, available, _ in rows):
            raise ForwardSessionRunnerError("decision uses a source event unavailable at decision time")
        feature_clock = None
        optional_clocks = {
            "feature_started_at": feature_started_at,
            "feature_ready_at": feature_ready_at,
            "model_inference_started_at": model_inference_started_at,
            "model_inference_completed_at": model_inference_completed_at,
        }
        normalized_clocks: dict[str, datetime | None] = {}
        for name, value in optional_clocks.items():
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ForwardSessionRunnerError(f"{name.replace('_', ' ')} must be timezone-aware")
            normalized_clocks[name] = value.astimezone(timezone.utc) if value is not None else None
        if not rows and any(value is not None for value in normalized_clocks.values()):
            raise ForwardSessionRunnerError("feature and inference clocks cannot be attested without source inputs")
        if feature_ready_at is not None:
            if not rows:
                raise ForwardSessionRunnerError("feature-ready time cannot be attested without source inputs")
            feature_clock = normalized_clocks["feature_ready_at"]
            latest_input = max(datetime.fromisoformat(available).astimezone(timezone.utc)
                               for _, _, available, _ in rows)
            assert feature_clock is not None
            if feature_clock < latest_input or feature_clock > clock:
                raise ForwardSessionRunnerError(
                    "feature-ready time must follow all input availability and precede the signal decision")
        feature_start_clock = normalized_clocks["feature_started_at"]
        inference_start_clock = normalized_clocks["model_inference_started_at"]
        inference_end_clock = normalized_clocks["model_inference_completed_at"]
        if feature_start_clock is not None:
            if not rows:
                raise ForwardSessionRunnerError("feature computation cannot be attested without source inputs")
            earliest_input = min(datetime.fromisoformat(available).astimezone(timezone.utc)
                                 for _, _, available, _ in rows)
            if feature_start_clock < earliest_input or feature_start_clock > clock:
                raise ForwardSessionRunnerError("feature computation start must follow inputs and precede decision")
        if feature_start_clock and feature_clock and feature_start_clock > feature_clock:
            raise ForwardSessionRunnerError("feature computation start cannot follow feature-ready time")
        if inference_start_clock and feature_clock and inference_start_clock < feature_clock:
            raise ForwardSessionRunnerError("model inference cannot start before features are ready")
        if inference_start_clock and inference_end_clock and inference_end_clock < inference_start_clock:
            raise ForwardSessionRunnerError("model inference completion cannot precede its start")
        if inference_end_clock and inference_end_clock > clock:
            raise ForwardSessionRunnerError("model inference cannot complete after the signal decision")
        max_quote_age = self._max_quote_age(session_id)
        stale = []
        quote_ages_ms = []
        input_available = []
        for event_id, kind, _, event_json in rows:
            input_event = MarketEvent.from_dict(json.loads(event_json))
            input_available.append(input_event.available_at.astimezone(timezone.utc))
            if kind != "quote":
                continue
            source_time = input_event.event_time.astimezone(timezone.utc)
            quote_ages_ms.append((clock - source_time).total_seconds() * 1000)
            if source_time > clock or clock - source_time > timedelta(milliseconds=max_quote_age):
                stale.append(event_id)
        if stale and outcome != "DATA_UNUSABLE":
            current_mode = self.operating_modes.mode(session_id)
            if current_mode not in {OperatingMode.DEGRADED, OperatingMode.HALTED}:
                self.set_operating_mode(
                    session_id=session_id, mode=OperatingMode.DEGRADED,
                    event_id=f"stale-input:{decision_id}", occurred_at=clock,
                    reason="stale decision quote: " + ",".join(sorted(stale)))
            raise ForwardSessionRunnerError(
                f"decision quote exceeds configured maximum age of {max_quote_age}ms: {', '.join(sorted(stale))}")
        if forecast is not None:
            decision_payload = {**decision_payload, "expected_value_forecast": forecast}
        body = {"session_id": session_id, "strategy_id": strategy_id, "decision_id": decision_id,
                "outcome": outcome, "decided_at": clock.isoformat(), "input_event_ids": list(unique_ids),
                "as_of": max(input_available).isoformat() if input_available else None,
                "last_good_quote_age_ms": max(quote_ages_ms) if quote_ages_ms else None,
                "feature_ready_at": feature_clock.isoformat() if feature_clock else None,
                "feature_started_at": feature_start_clock.isoformat() if feature_start_clock else None,
                "model_inference_started_at": inference_start_clock.isoformat() if inference_start_clock else None,
                "model_inference_completed_at": inference_end_clock.isoformat() if inference_end_clock else None,
                "reason_codes": sorted(set(reason_codes)), "payload": decision_payload}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        existing = self._con.execute("SELECT record_sha256, record_json FROM runner_decisions WHERE session_id=? AND decision_id=?",
                                     [session_id, decision_id]).fetchone()
        if existing:
            if existing[0] != digest:
                prior_body = json.loads(existing[1])
                legacy_keys = {"feature_ready_at", "feature_started_at", "model_inference_started_at",
                               "model_inference_completed_at"}
                legacy_body = {key: value for key, value in body.items() if key not in legacy_keys}
                if not any(key in prior_body for key in legacy_keys) and prior_body == legacy_body:
                    return False
                raise ForwardSessionRunnerError("decision ID reused with conflicting content")
            return False
        prior = self._con.execute("SELECT MAX(decided_at) FROM runner_decisions WHERE session_id=?",
                                  [session_id]).fetchone()[0]
        if prior is not None and clock < datetime.fromisoformat(prior):
            raise ForwardSessionRunnerError("decision clock cannot move backwards within a session")
        if forecast is not None:
            prior_forecasts = self._con.execute(
                "SELECT record_json FROM runner_decisions WHERE session_id=? ORDER BY decided_at,decision_id",
                [session_id]).fetchall()
            previous_versions = []
            for (encoded_prior,) in prior_forecasts:
                prior_payload = json.loads(encoded_prior).get("payload", {})
                prior_forecast = prior_payload.get("expected_value_forecast") if isinstance(prior_payload, dict) else None
                if isinstance(prior_forecast, dict) and prior_forecast.get("candidate_id") == forecast["candidate_id"]:
                    previous_versions.append(prior_forecast)
            last_version = max((row["version"] for row in previous_versions), default=0)
            if forecast["version"] != last_version + 1:
                raise ForwardSessionRunnerError("expected-value forecast revisions must use the next immutable version")
            if previous_versions and datetime.fromisoformat(forecast["forecasted_at_utc"]) <= datetime.fromisoformat(
                    max(row["forecasted_at_utc"] for row in previous_versions)):
                raise ForwardSessionRunnerError("forecast revisions must be newly published, not retroactive")
        self._con.execute("BEGIN IMMEDIATE")
        try:
            if forecast is not None:
                self._append_audit("expected_value_forecast", session_id, decision_id, clock,
                                   {**forecast, "decision_id": decision_id, "strategy_id": strategy_id})
            self._con.execute("INSERT INTO runner_decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
                              [session_id, decision_id, strategy_id, outcome, clock.isoformat(), digest, canonical])
            self._append_audit("decision", session_id, decision_id, clock,
                               {**body, "provenance": self.provenance})
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise
        self.record_component_heartbeat(
            session_id=session_id, component="strategy_process",
            heartbeat_id=f"decision:{decision_id}", occurred_at=clock,
            last_good_event_id=decision_id, last_good_event_at=clock)
        return True

    def record_risk_verdict(self, *, session_id: str, decision_id: str, verdict_id: str,
                            allowed: bool, policy_id: str, policy_sha256: str,
                            reason_codes: tuple[str, ...] = (), assessed_at: datetime | None = None,
                            risk_model_evidence: object | None = None) -> bool:
        """Persist the immutable policy verdict before any paper order intent."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("risk verdicts are accepted only in an OPEN session")
        if not all(value.strip() for value in (decision_id, verdict_id, policy_id)):
            raise ForwardSessionRunnerError("risk verdict identity and policy are required")
        if type(allowed) is not bool or re.fullmatch(r"[0-9a-f]{64}", policy_sha256) is None:
            raise ForwardSessionRunnerError("risk verdict needs an explicit boolean and policy SHA-256")
        decision = self._con.execute(
            "SELECT outcome, decided_at FROM runner_decisions WHERE session_id=? AND decision_id=?",
            [session_id, decision_id]).fetchone()
        if decision is None or decision[0] not in EXECUTABLE_DECISION_OUTCOMES:
            raise ForwardSessionRunnerError("risk verdict requires a journaled executable decision")
        assessed_at = assessed_at or capture_local_time(self.clock, label="risk assessment timestamp")
        if assessed_at.tzinfo is None or assessed_at.utcoffset() is None:
            raise ForwardSessionRunnerError("risk assessment time must be timezone aware")
        occurred = assessed_at.astimezone(timezone.utc)
        if occurred < datetime.fromisoformat(decision[1]):
            raise ForwardSessionRunnerError("risk verdict cannot precede its decision")
        effective_allowed = allowed
        effective_reasons = set(reason_codes)
        risk_guard_record: dict[str, Any] | None = None
        if allowed or risk_model_evidence is not None:
            from financial_brain.learning.risk_model_guard import (
                RiskModelEvidence, RiskModelGuardError, evaluate_risk_model_guard,
            )

            try:
                if not isinstance(risk_model_evidence, RiskModelEvidence):
                    raise RiskModelGuardError("typed risk-model evidence is required")
                guard = evaluate_risk_model_guard(risk_model_evidence)
                risk_guard_record = {
                    "permitted_for_research_paper": guard.permitted_for_research_paper,
                    "reasons": list(guard.reasons),
                    "evidence": {name: getattr(risk_model_evidence, name)
                                 for name in risk_model_evidence.__dataclass_fields__},
                    "observation_coverage": guard.observation_coverage,
                    "correlation_excess": guard.correlation_excess,
                    "risk_budget_excess": guard.risk_budget_excess,
                    "evidence_sha256": guard.evidence_sha256,
                    "live_execution_allowed": False,
                }
                manifest_row = self._con.execute(
                    "SELECT manifest_json FROM runner_decision_manifests WHERE session_id=? AND decision_id=?",
                    [session_id, decision_id]).fetchone()
                if manifest_row is None:
                    raise RiskModelGuardError("approved risk verdict requires a persisted tail-risk decision manifest")
                bound_manifest = json.loads(manifest_row[0])
                numeric_bindings = (
                    ("expected_tail_loss_fraction", risk_model_evidence.estimated_tail_loss_fraction),
                    ("tail_loss_uncertainty_fraction",
                     risk_model_evidence.estimated_tail_loss_uncertainty_fraction),
                    ("risk_budget_fraction", risk_model_evidence.risk_budget_fraction),
                )
                if (any(Decimal(bound_manifest.get(key, "NaN")) != Decimal(str(value))
                        for key, value in numeric_bindings)
                        or bound_manifest.get("tail_risk_evidence_sha256") != guard.evidence_sha256):
                    raise RiskModelGuardError("decision manifest tail-risk fields differ from the evaluated evidence")
                if not guard.permitted_for_research_paper:
                    effective_allowed = False
                    effective_reasons.add("RISK_MODEL_GUARD_BLOCKED")
                    effective_reasons.update(guard.reasons)
            except RiskModelGuardError as exc:
                effective_allowed = False
                effective_reasons.update({"RISK_MODEL_GUARD_BLOCKED", "RISK_MODEL_EVIDENCE_INVALID"})
                risk_guard_record = {"permitted_for_research_paper": False,
                                     "reasons": ["RISK_MODEL_EVIDENCE_INVALID", str(exc)],
                                     "evidence_sha256": None, "live_execution_allowed": False}
        record = {"session_id": session_id, "decision_id": decision_id, "verdict_id": verdict_id,
                  "allowed": effective_allowed, "policy_id": policy_id, "policy_sha256": policy_sha256,
                  "reason_codes": sorted(effective_reasons), "assessed_at": occurred.isoformat(),
                  "risk_model_guard": risk_guard_record}
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        previous = self._con.execute("SELECT record_sha256 FROM runner_risk_verdicts "
                                      "WHERE session_id=? AND decision_id=?", [session_id, decision_id]).fetchone()
        if previous:
            if previous[0] != digest:
                raise ForwardSessionRunnerError("risk verdict conflicts with the immutable prior verdict")
            return False
        self._con.execute("INSERT INTO runner_risk_verdicts VALUES (?, ?, ?, ?, ?, ?)",
                          [session_id, decision_id, verdict_id, int(effective_allowed), digest, canonical])
        self._append_audit("risk_verdict", session_id, verdict_id, occurred,
                           {**record, "provenance": self.provenance})
        self._con.commit()
        critical_reasons = {
            "DAILY_LOSS_LIMIT": "DAILY_LOSS",
            "DRAWDOWN_LIMIT": "DRAWDOWN",
            "STALE_FEED": "STALE_FEED",
            "RECONCILIATION_MISMATCH": "RECONCILIATION_MISMATCH",
            "LOST_HEARTBEAT": "LOST_HEARTBEAT",
            "BROKER_STATE_UNKNOWN": "BROKER_STATE_UNKNOWN",
            "RISK_LIMIT_BREACH": "RISK_LIMIT_BREACH",
            "RISK_MODEL_GUARD_BLOCKED": "RISK_LIMIT_BREACH",
            "FORCED_LIQUIDATION": "RISK_LIMIT_BREACH",
        }
        if not effective_allowed:
            for reason_code in sorted(effective_reasons):
                kill_reason = critical_reasons.get(reason_code)
                if kill_reason is not None:
                    self.paper_kill_switch.trip(
                        event_id=f"risk:{session_id}:{decision_id}:{verdict_id}:{kill_reason}",
                        reason=kill_reason, occurred_at=occurred,
                        evidence_hash=digest, actor_id="risk-engine", actor_type="system")
        return True

    def _require_paper_entries_enabled(self) -> None:
        if self.paper_kill_switch.active:
            reasons = ",".join(self.paper_kill_switch.active_reasons)
            raise ForwardSessionRunnerError(f"paper kill switch is active: {reasons}")

    def _require_resolved_paper_oco(self, session_id: str) -> None:
        """Block new paper exposure while any OCO sibling cancel/race is unresolved."""
        prefix = f"oco:{session_id}::"
        unresolved = [order_id for order_id in self.order_journal.order_ids()
                      if order_id.startswith(prefix)
                      and (history := self.order_journal.replay(order_id))
                      and history[-1]["state"] in {"CANCEL_PENDING", "UNKNOWN"}]
        if unresolved:
            raise ForwardSessionRunnerError(
                "new paper exposure is blocked by unresolved OCO groups: " + ",".join(sorted(unresolved)))

    def record_decision_manifest(self, *, session_id: str, decision_id: str,
                                 manifest: dict[str, Any]) -> str:
        """Bind a strict canonical decision manifest to its journaled source events."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("decision manifests are accepted only in an OPEN session")
        if not isinstance(manifest, dict) or manifest.get("schema") != "fb.decision.v3":
            raise ForwardSessionRunnerError("new session decisions require tail-risk-complete manifest schema v3")
        try:
            canonical = canonical_bytes(manifest)
        except ManifestError as exc:
            raise ForwardSessionRunnerError(f"invalid canonical decision manifest: {exc}") from exc
        digest = hashlib.sha256(canonical).hexdigest()
        config = self.state_store.config(session_id)
        decision_row = self._con.execute("SELECT record_json FROM runner_decisions "
                                          "WHERE session_id=? AND decision_id=?",
                                          [session_id, decision_id]).fetchone()
        if decision_row is None:
            raise ForwardSessionRunnerError("decision manifest requires a persisted decision")
        decision = json.loads(decision_row[0])
        decision_at = datetime.fromisoformat(decision["decided_at"].replace("Z", "+00:00"))
        manifest_at = datetime.fromisoformat(manifest["decision_at_utc"].replace("Z", "+00:00"))
        if manifest["decision_id"] != decision_id or manifest["day"] != config.exchange_date.isoformat():
            raise ForwardSessionRunnerError("decision manifest identity or exchange date mismatches session")
        if config.mode == "LIVE_PAPER":
            decision_payload = decision.get("payload", {})
            if (not isinstance(decision_payload, dict)
                    or decision_payload.get("feature_ids") != manifest["feature_ids"]
                    or decision_payload.get("feature_schema_sha256") != manifest["feature_schema_sha256"]):
                raise ForwardSessionRunnerError(
                    "LIVE_PAPER decision feature contract differs from its availability evidence"
                )
            expected_universe_sha = _canonical_sha256(sorted(config.instrument_universe))
            expected_risk_sha = _canonical_sha256(config.constraints["risk_limits"])
            expected_cost_sha = self._resolved_cost_schedule(session_id).digest()
            if manifest["strategy_sha256"] != config.strategy_sha256:
                raise ForwardSessionRunnerError("decision strategy hash differs from the frozen session strategy")
            if manifest["benchmark_id"] != config.benchmark:
                raise ForwardSessionRunnerError("decision benchmark differs from the frozen session benchmark")
            if Decimal(manifest["capital_inr"]) != Decimal(config.capital):
                raise ForwardSessionRunnerError("decision capital differs from frozen session capital")
            if manifest["universe_sha256"] != expected_universe_sha:
                raise ForwardSessionRunnerError("decision universe hash differs from the frozen session universe")
            if manifest["risk_limits_sha256"] != expected_risk_sha:
                raise ForwardSessionRunnerError("decision risk hash differs from frozen session risk limits")
            if manifest["cost_model_sha256"] != expected_cost_sha:
                raise ForwardSessionRunnerError("decision cost hash differs from the frozen session cost schedule")
            forecast = decision_payload.get("expected_value_forecast") if isinstance(decision_payload, dict) else None
            if (decision["outcome"] == "TRADE"
                    or isinstance(decision_payload.get("candidate_intent"), dict)):
                if not isinstance(forecast, dict):
                    raise ForwardSessionRunnerError("LIVE_PAPER decision manifest lacks its pre-entry forecast")
                earliest_entry = datetime.fromisoformat(manifest["entry_earliest_at_utc"].replace("Z", "+00:00"))
                if datetime.fromisoformat(forecast["forecasted_at_utc"]) >= earliest_entry.astimezone(timezone.utc):
                    raise ForwardSessionRunnerError("expected-value forecast must precede the earliest execution clock")
                if (forecast["predicted_return_fraction"] != manifest["predicted_return_fraction"] or
                        forecast["predicted_cost_fraction"] != manifest["predicted_cost_fraction"] or
                        forecast["forecast"] != manifest["forecast"] or
                        forecast["model_sha256"] != manifest["model_sha256"] or
                        forecast["cost_model_sha256"] != manifest["cost_model_sha256"]):
                    raise ForwardSessionRunnerError(
                        "decision manifest expected-value forecast differs from the frozen decision")
        if manifest_at.astimezone(timezone.utc) != decision_at.astimezone(timezone.utc):
            raise ForwardSessionRunnerError("decision manifest time differs from the durable decision")
        source_ids = {source["source_id"] for source in manifest["sources"]}
        if source_ids != set(decision["input_event_ids"]):
            raise ForwardSessionRunnerError("decision manifest sources must exactly match decision inputs")
        for source in manifest["sources"]:
            row = self._con.execute("SELECT event_sha256, event_json FROM runner_events "
                                    "WHERE session_id=? AND event_id=?",
                                    [session_id, source["source_id"]]).fetchone()
            if row is None or row[0] != source["sha256"]:
                raise ForwardSessionRunnerError("decision manifest source hash differs from journaled market event")
            event = json.loads(row[1])
            if config.mode == "LIVE_PAPER" and event["kind"] == EventKind.BAR.value:
                if event["payload"].get("interval_seconds") != config.constraints["signal_interval_seconds"]:
                    raise ForwardSessionRunnerError(
                        "decision source bar interval differs from frozen signal_interval_seconds")
            for manifest_key, event_key in (("published_at_utc", "event_time"),
                                            ("received_at_utc", "received_at"),
                                            ("available_at_utc", "available_at")):
                source_time = datetime.fromisoformat(source[manifest_key].replace("Z", "+00:00"))
                event_time = datetime.fromisoformat(event[event_key].replace("Z", "+00:00"))
                if source_time.astimezone(timezone.utc) != event_time.astimezone(timezone.utc):
                    raise ForwardSessionRunnerError("decision manifest source clock differs from market event")
        encoded = canonical.decode("utf-8")
        previous = self._con.execute("SELECT manifest_sha256 FROM runner_decision_manifests "
                                     "WHERE session_id=? AND decision_id=?", [session_id, decision_id]).fetchone()
        if previous:
            if previous[0] != digest:
                raise ForwardSessionRunnerError("decision manifest conflicts with immutable prior manifest")
            return digest
        self._con.execute("INSERT INTO runner_decision_manifests VALUES (?, ?, ?, ?)",
                          [session_id, decision_id, digest, encoded])
        self._append_audit("decision_manifest", session_id, decision_id, decision_at,
                           {"decision_id": decision_id, "manifest_sha256": digest,
                            "manifest": json.loads(encoded), "provenance": self.provenance})
        self._con.commit()
        return digest

    def records(self, session_id: str) -> dict[str, Any]:
        """Return the deterministic persisted event and decision trace for reanalysis."""
        events = [json.loads(row[0]) | {"ingested_at": row[1], "ingest_clock_source": row[2]}
                  for row in self._con.execute(
            "SELECT event_json, ingested_at, ingest_clock_source FROM runner_events "
            "WHERE session_id=? AND kind NOT IN ('preflight','calendar_plan') "
            "ORDER BY available_at, event_id",
            [session_id]).fetchall()]
        lifecycle = [json.loads(row[0]) for row in self._con.execute(
            "SELECT event_json FROM runner_events WHERE session_id=? AND kind IN ('preflight','calendar_plan') "
            "ORDER BY available_at, event_id",
            [session_id]).fetchall()]
        decisions = [json.loads(row[0]) for row in self._con.execute(
            "SELECT record_json FROM runner_decisions WHERE session_id=? ORDER BY decided_at, decision_id",
            [session_id]).fetchall()]
        intents = [json.loads(row[0]) for row in self._con.execute(
            "SELECT request_json FROM paper_intents WHERE session_id=? ORDER BY order_id",
            [session_id]).fetchall()]
        receipts = [json.loads(row[0]) for row in self._con.execute(
            "SELECT receipt_json FROM paper_execution_receipts WHERE session_id=? ORDER BY rowid",
            [session_id]).fetchall()]
        reports = [json.loads(row[0]) for row in self._con.execute(
            "SELECT report_json FROM runner_session_reports WHERE session_id=? ORDER BY session_id",
            [session_id]).fetchall()]
        accounting = self._rebuild_accounting(session_id, events, intents, receipts)
        risk_verdicts = [json.loads(row[0]) for row in self._con.execute(
            "SELECT record_json FROM runner_risk_verdicts WHERE session_id=? ORDER BY decision_id",
            [session_id]).fetchall()]
        decision_manifests = [json.loads(row[0]) for row in self._con.execute(
            "SELECT manifest_json FROM runner_decision_manifests WHERE session_id=? ORDER BY decision_id",
            [session_id]).fetchall()]
        data_rejections = [json.loads(row[0]) for row in self._con.execute(
            "SELECT record_json FROM runner_data_rejections WHERE session_id=? ORDER BY rejection_id",
            [session_id]).fetchall()]
        audit_log = self.durable.audit_records(session_id)
        expected_value_forecasts = [row["record"] for row in audit_log
                                    if row["kind"] == "expected_value_forecast"]
        exposure_rows = {row["record"]["exposure_id"]: row["record"] for row in audit_log
                         if row["kind"] == "unresolved_exposure"}
        resolved_exposure_ids = {row["record"]["exposure_id"] for row in audit_log
                                 if row["kind"] == "unresolved_exposure_resolution"}
        unresolved_exposures = [exposure_rows[key] for key in sorted(exposure_rows)
                                if key not in resolved_exposure_ids]
        order_events: list[dict[str, Any]] = []
        prefix = f"{session_id}::"
        for journal_order_id in self.order_journal.order_ids():
            if journal_order_id.startswith(prefix):
                paper_order_id = journal_order_id[len(prefix):]
                order_events.extend(
                    event | {"session_id": session_id, "paper_order_id": paper_order_id}
                    for event in self.order_journal.replay(journal_order_id))
            elif journal_order_id.startswith(f"oco:{prefix}"):
                group_id = journal_order_id[len("oco:"):]
                order_events.extend(
                    event | {"session_id": session_id, "paper_order_id": f"oco:{group_id[len(prefix):]}"}
                    for event in self.order_journal.replay(journal_order_id))
        result = {"events": events, "decisions": decisions, "lifecycle": lifecycle,
                  "intents": intents, "execution_receipts": receipts, "session_reports": reports,
                  "order_events": order_events,
                  "risk_verdicts": risk_verdicts, "decision_manifests": decision_manifests,
                  "expected_value_forecasts": expected_value_forecasts,
                  "data_rejections": data_rejections,
                  "unresolved_exposures": unresolved_exposures,
                  "audit_log": audit_log, "accounting": accounting}
        result["timing_telemetry"] = _timing_telemetry(result)
        result["component_heartbeats"] = self.heartbeats.latest(session_id)
        result["operating_mode"] = self.operating_modes.mode(session_id).value
        result["operating_mode_events"] = self.operating_modes.events(session_id)
        result["handler_recovery_events"] = self.recovery.events(session_id)
        return result

    def _forced_liquidation_events(self, session_id: str,
                                   records: dict[str, Any]) -> list[dict[str, Any]]:
        """Derive only fully filled, policy-authorized close events from durable runner rows."""
        decisions = {row["decision_id"]: row for row in records["decisions"]}
        risks = {row["decision_id"]: row for row in records["risk_verdicts"]}
        intents_by_decision: dict[str, list[dict[str, Any]]] = {}
        for intent in records["intents"]:
            intents_by_decision.setdefault(intent["decision_id"], []).append(intent)
        receipts = {row["order_id"]: row for row in records["execution_receipts"]}
        order_events = {row["paper_order_id"]: row for row in records["order_events"]
                        if row.get("paper_order_id") and row.get("state") == "FILLED"}
        output: list[dict[str, Any]] = []
        for decision_id, decision in sorted(decisions.items()):
            payload = decision.get("payload", {})
            if (decision.get("outcome") != "CLOSE_POSITION" or not isinstance(payload, dict)
                    or payload.get("exit_reason") != "FORCED_LIQUIDATION"):
                continue
            risk = risks.get(decision_id)
            if (risk is None or risk.get("allowed") is not True
                    or "FORCED_LIQUIDATION" not in risk.get("reason_codes", [])):
                continue
            intents = intents_by_decision.get(decision_id, [])
            if len(intents) != 1:
                continue
            intent = intents[0]
            receipt = receipts.get(intent.get("order_id"))
            order_event = order_events.get(intent.get("order_id"))
            quantity = payload.get("shares")
            instrument = payload.get("instrument_id")
            if receipt is None:
                continue
            receipt_sha256 = hashlib.sha256(json.dumps(
                receipt, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")).hexdigest()
            if (intent.get("side") != "SELL" or intent.get("quantity") != quantity
                    or intent.get("instrument_id") != instrument
                    or receipt.get("status") != "FILLED"
                    or receipt.get("side") != "SELL" or receipt.get("filled_quantity") != quantity
                    or receipt.get("requested_quantity") != quantity
                    or order_event is None or order_event.get("filled_quantity") != quantity
                    or order_event.get("fill_evidence_id") != receipt_sha256
                    or records["accounting"].get("positions", {}).get(instrument, 0) != 0):
                continue
            market_event, market_event_sha256 = self.source_event(session_id, intent["event_id"])
            if market_event.instrument_id != instrument or market_event.sha256() != market_event_sha256:
                continue
            risk_row = self._con.execute(
                "SELECT record_sha256 FROM runner_risk_verdicts WHERE session_id=? AND decision_id=?",
                [session_id, decision_id]).fetchone()
            decision_row = self._con.execute(
                "SELECT record_sha256 FROM runner_decisions WHERE session_id=? AND decision_id=?",
                [session_id, decision_id]).fetchone()
            stored_receipt = self._con.execute(
                "SELECT receipt_sha256 FROM paper_execution_receipts WHERE session_id=? AND order_id=?",
                [session_id, intent["order_id"]]).fetchone()
            intent_row = self._con.execute(
                "SELECT request_sha256 FROM paper_intents WHERE session_id=? AND order_id=?",
                [session_id, intent["order_id"]]).fetchone()
            if (risk_row is None or decision_row is None or intent_row is None or stored_receipt is None
                    or decision_row[0] != hashlib.sha256(json.dumps(
                        decision, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8")).hexdigest()
                    or risk_row[0] != hashlib.sha256(json.dumps(
                        risk, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8")).hexdigest()
                    or intent_row[0] != hashlib.sha256(json.dumps(
                        intent, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8")).hexdigest()
                    or stored_receipt[0] != receipt_sha256):
                continue
            body = {
                "schema": "fb.forward.forced-liquidation-event.v1",
                "session_id": session_id,
                "decision_id": decision_id,
                "decision_sha256": hashlib.sha256(json.dumps(
                    decision, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")).hexdigest(),
                "risk_verdict_id": risk["verdict_id"],
                "risk_verdict_sha256": risk_row[0],
                "policy_sha256": risk["policy_sha256"],
                "order_id": intent["order_id"],
                "order_intent_sha256": intent_row[0],
                "fill_receipt_sha256": receipt_sha256,
                "source_event_id": intent["event_id"],
                "source_event_sha256": market_event_sha256,
                "instrument_id": instrument,
                "filled_quantity": quantity,
                "occurred_at_utc": receipt["simulated_at"],
            }
            output.append(body | {"event_sha256": hashlib.sha256(json.dumps(
                body, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")).hexdigest()})
        return output

    def build_long_horizon_risk_report_from_ledger(
        self, *, ledger_id: str, benchmark_id: str, expected_sessions: tuple[date, ...],
        benchmark_returns: dict[str, dict[str, Any]], cash_returns: dict[str, dict[str, Any]],
        rolling_window_sessions: int = 250, ruin_horizon_sessions: int = 250,
        ruin_threshold_fraction: float = 0.5, bootstrap_paths: int = 2000,
        block_size: int = 10, minimum_history_sessions: int = 250, seed: int = 1729,
    ) -> dict[str, Any]:
        """Build long-horizon risk only from complete ledger closes and point-in-time returns.

        ``benchmark_returns`` and ``cash_returns`` are keyed by ISO exchange date. Each
        observation must contain ``return``, ``source_id``, ``source_sha256`` and
        ``available_at_utc``. Every expected session must have one unique closed runner
        session and both return observations available by that session's reconciliation.
        Cash weight is the mean of opening and closing cash/equity snapshots.
        """
        from financial_brain.forward_edge.performance_report import (
            LongHorizonRiskSession, PerformanceReportError, build_long_horizon_risk_report,
        )

        if not ledger_id.strip() or not benchmark_id.strip() or not expected_sessions:
            raise ForwardSessionRunnerError("long-horizon reporting requires a ledger, benchmark and dates")
        expected = tuple(expected_sessions)
        if expected != tuple(sorted(expected)) or len(set(expected)) != len(expected):
            raise ForwardSessionRunnerError("long-horizon expected sessions must be unique and chronological")
        expected_keys = {value.isoformat() for value in expected}
        if set(benchmark_returns) != expected_keys or set(cash_returns) != expected_keys:
            raise ForwardSessionRunnerError(
                "benchmark and cash-return evidence must cover exactly every expected session")

        ledger_configs: list[tuple[str, ForwardRunConfig]] = []
        sessions_by_date: dict[date, list[tuple[str, ForwardRunConfig]]] = {}
        for candidate_id in self.state_store.session_ids():
            config = self.state_store.config(candidate_id)
            if config.ledger_id != ledger_id:
                continue
            ledger_configs.append((candidate_id, config))
            if expected[0] <= config.exchange_date <= expected[-1]:
                sessions_by_date.setdefault(config.exchange_date, []).append((candidate_id, config))
        if any(config.exchange_date < expected[0] for _, config in ledger_configs):
            raise ForwardSessionRunnerError(
                "long-horizon series must start at the ledger's first session or include a persisted opening checkpoint")
        if set(sessions_by_date) != set(expected) or any(len(rows) != 1 for rows in sessions_by_date.values()):
            raise ForwardSessionRunnerError(
                "paper ledger needs exactly one runner session for every expected exchange date")

        rows: list[LongHorizonRiskSession] = []
        previous_equity: Decimal | None = None
        previous_cash: Decimal | None = None
        opening_capital: Decimal | None = None
        for exchange_date in expected:
            session_id, config = sessions_by_date[exchange_date][0]
            if config.benchmark != benchmark_id:
                raise ForwardSessionRunnerError("paper session benchmark differs from supplied benchmark evidence")
            if self.state_store.state(session_id) is not SessionState.CLOSED:
                raise ForwardSessionRunnerError(f"paper session {session_id} is not completely closed")
            records = self.records(session_id)
            reports = records["session_reports"]
            if len(reports) != 1 or not isinstance(reports[0], dict):
                raise ForwardSessionRunnerError(f"paper session {session_id} lacks one persisted close report")
            close_report = reports[0]
            report_body = {key: value for key, value in close_report.items() if key != "report_sha256"}
            report_hash = self._sha256(report_body)
            reconciliation = close_report.get("day_end_reconciliation")
            if (close_report.get("status") != "CLOSED"
                    or close_report.get("report_sha256") != report_hash
                    or not isinstance(reconciliation, dict)):
                raise ForwardSessionRunnerError(f"paper session {session_id} close report is invalid")
            reconciliation_body = {
                key: value for key, value in reconciliation.items() if key != "reconciliation_sha256"
            }
            reconciliation_hash = self._sha256(reconciliation_body)
            accounting = records.get("accounting")
            if not isinstance(accounting, dict):
                raise ForwardSessionRunnerError(f"paper session {session_id} has no rebuilt accounting")
            try:
                accounting_charges = Decimal(str(accounting.get("charges_inr", "NaN")))
                accounting_cash = Decimal(str(accounting.get("cash_inr", "NaN")))
            except InvalidOperation as exc:
                raise ForwardSessionRunnerError(
                    f"paper session {session_id} accounting cash or charges are malformed") from exc
            flat_cash_day = (
                accounting.get("status") in {"RECONCILED_GROSS", "RECONCILED_NET"}
                and accounting.get("cash_reconciled") is True
                and accounting.get("errors") == []
                and accounting.get("unresolved_order_ids") == []
                and type(accounting.get("filled_order_count")) is int
                and accounting.get("filled_order_count") == 0
                and accounting.get("positions") == {}
                and accounting_charges.is_finite() and accounting_charges == 0
                and accounting_cash.is_finite() and accounting_cash == config.capital
            )
            if (reconciliation.get("reconciliation_sha256") != reconciliation_hash
                    or reconciliation.get("reconciled") is not True
                    or (reconciliation.get("profitability_eligible") is not True and not flat_cash_day)
                    or reconciliation.get("cash_reconciled") is not True
                    or reconciliation.get("fees_reconciled") is not True
                    or reconciliation.get("inventory_reconciled") is not True
                    or reconciliation.get("fixture_gross_only") is True):
                raise ForwardSessionRunnerError(
                    f"paper session {session_id} lacks reconciled, cost-complete observed-book evidence")
            try:
                close_at = datetime.fromisoformat(str(reconciliation["reconciled_at_utc"]))
                closing_equity = Decimal(str(reconciliation["marked_equity_inr"]))
                closing_cash = Decimal(str(reconciliation["cash_inr"]))
                reconciled_charges = Decimal(str(reconciliation["charges_inr"]))
                capital = Decimal(config.capital)
            except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                raise ForwardSessionRunnerError(f"paper session {session_id} has malformed equity data") from exc
            if (close_at.tzinfo is None or not closing_equity.is_finite() or closing_equity <= 0
                    or not closing_cash.is_finite() or closing_cash < 0 or closing_cash > closing_equity):
                raise ForwardSessionRunnerError(f"paper session {session_id} equity/cash snapshots are invalid")
            if (not reconciled_charges.is_finite() or reconciled_charges < 0
                    or accounting_cash != closing_cash or accounting_charges != reconciled_charges
                    or accounting.get("positions") != reconciliation.get("positions")):
                raise ForwardSessionRunnerError(
                    f"paper session {session_id} close report differs from rebuilt ledger accounting")
            if opening_capital is None:
                opening_capital = capital
                previous_equity = capital
                previous_cash = capital
            elif capital != opening_capital:
                raise ForwardSessionRunnerError("sessions sharing a paper ledger changed opening capital")
            assert previous_equity is not None and previous_cash is not None
            if previous_equity <= 0 or previous_cash < 0 or previous_cash > previous_equity:
                raise ForwardSessionRunnerError("prior paper close cannot support a cash allocation estimate")
            opening_equity = previous_equity
            net_return = float(closing_equity / opening_equity - Decimal(1))
            cash_weight = float((previous_cash / previous_equity
                                 + closing_cash / closing_equity) / Decimal(2))

            def observation(source_rows: dict[str, dict[str, Any]], label: str,
                            session_key: str, cutoff: datetime) -> tuple[float, str, str, str]:
                value = source_rows[session_key]
                if not isinstance(value, dict) or set(value) != {
                    "return", "source_id", "source_sha256", "available_at_utc"
                }:
                    raise ForwardSessionRunnerError(f"{label} observation fields are incomplete")
                result = value["return"]
                source_id, source_hash = value["source_id"], value["source_sha256"]
                try:
                    available_at = datetime.fromisoformat(str(value["available_at_utc"]).replace("Z", "+00:00"))
                    numeric = float(result)
                except (TypeError, ValueError) as exc:
                    raise ForwardSessionRunnerError(f"{label} observation is malformed") from exc
                if (isinstance(result, bool) or not math.isfinite(numeric) or numeric <= -1
                        or not isinstance(source_id, str) or not source_id.strip()
                        or not isinstance(source_hash, str)
                        or re.fullmatch(r"[0-9a-f]{64}", source_hash) is None
                        or available_at.tzinfo is None or available_at > cutoff):
                    raise ForwardSessionRunnerError(
                        f"{label} observation is invalid or was unavailable at the paper session close")
                return numeric, source_id, source_hash, available_at.astimezone(timezone.utc).isoformat()

            try:
                benchmark_return, benchmark_source_id, benchmark_hash, benchmark_available_at = observation(
                    benchmark_returns, "benchmark", exchange_date.isoformat(), close_at)
                cash_return, cash_source_id, cash_hash, cash_available_at = observation(
                    cash_returns, "cash-rate", exchange_date.isoformat(), close_at)
                rows.append(LongHorizonRiskSession(
                    session=exchange_date, net_return=net_return, opening_equity=float(opening_equity),
                    cash_weight=cash_weight, benchmark_return=benchmark_return, cash_return=cash_return,
                    source_ids=tuple(sorted((
                        ("benchmark_return", benchmark_source_id), ("cash_return", cash_source_id),
                        ("paper_session_report", session_id),
                    ))),
                    source_hashes=tuple(sorted((
                        ("benchmark_return", benchmark_hash), ("cash_return", cash_hash),
                        ("paper_session_report", report_hash),
                    ))),
                    source_available_at_utc=tuple(sorted((
                        ("benchmark_return", benchmark_available_at),
                        ("cash_return", cash_available_at),
                        ("paper_session_report", close_at.astimezone(timezone.utc).isoformat()),
                    ))),
                    cash_weight_basis="MEAN_OPEN_CLOSE_RECONCILED_CASH_TO_EQUITY",
                ))
            except PerformanceReportError as exc:
                raise ForwardSessionRunnerError(f"paper history cannot form risk-report session: {exc}") from exc
            previous_equity, previous_cash = closing_equity, closing_cash

        try:
            return build_long_horizon_risk_report(
                sessions=tuple(rows), rolling_window_sessions=rolling_window_sessions,
                ruin_horizon_sessions=ruin_horizon_sessions,
                ruin_threshold_fraction=ruin_threshold_fraction, bootstrap_paths=bootstrap_paths,
                block_size=block_size, minimum_history_sessions=minimum_history_sessions, seed=seed,
            )
        except PerformanceReportError as exc:
            raise ForwardSessionRunnerError(f"long-horizon risk report inputs are invalid: {exc}") from exc

    def read_events_after(self, session_id: str, consumer_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
        """Read persisted market events after a consumer's acknowledged insertion offset."""
        if not consumer_id.strip():
            raise ForwardSessionRunnerError("event cursor consumer ID is required")
        if limit < 1 or limit > 10000:
            raise ForwardSessionRunnerError("event cursor read limit must be between 1 and 10000")
        row = self._con.execute(
            "SELECT event_offset FROM runner_event_cursors WHERE session_id=? AND consumer_id=?",
            [session_id, consumer_id]).fetchone()
        offset = int(row[0]) if row else 0
        rows = self._con.execute(
            "SELECT rowid,event_id,kind,available_at,ingested_at,ingest_clock_source,event_sha256,event_json "
            "FROM runner_events WHERE session_id=? AND rowid>? "
            "AND kind NOT IN ('preflight','calendar_plan') ORDER BY rowid LIMIT ?",
            [session_id, offset, limit]).fetchall()
        return [{"offset": int(item[0]), "event_id": item[1], "kind": item[2],
                 "available_at": item[3], "ingested_at": item[4], "ingest_clock_source": item[5],
                 "event_sha256": item[6], "event": json.loads(item[7])} for item in rows]

    def acknowledge_event_offset(self, session_id: str, consumer_id: str, *,
                                 expected_offset: int, through_offset: int,
                                 event_ids: tuple[str, ...], now: datetime | None = None) -> dict[str, Any]:
        """Advance an event cursor over an exact durable prefix using compare-and-swap."""
        consumer_id = consumer_id.strip()
        if not consumer_id:
            raise ForwardSessionRunnerError("event cursor consumer ID is required")
        if expected_offset < 0 or through_offset < 1 or through_offset <= expected_offset:
            raise ForwardSessionRunnerError("event cursor offsets must advance from a non-negative offset")
        if not event_ids or len(event_ids) != len(set(event_ids)):
            raise ForwardSessionRunnerError("event cursor acknowledgement requires unique event IDs")
        now = now or capture_local_time(self.clock, label="event cursor acknowledgement")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ForwardSessionRunnerError("event cursor timestamp must be timezone aware")
        updated_at = now.astimezone(timezone.utc).isoformat()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            current = self._con.execute(
                "SELECT event_offset,event_id,updated_at,cursor_sha256 FROM runner_event_cursors "
                "WHERE session_id=? AND consumer_id=?", [session_id, consumer_id]).fetchone()
            current_offset = int(current[0]) if current else 0
            if current and current_offset == through_offset:
                row = self._con.execute(
                    "SELECT event_id FROM runner_events WHERE session_id=? AND rowid=?",
                    [session_id, through_offset]).fetchone()
                if row and row[0] == event_ids[-1]:
                    self._con.commit()
                    return {"session_id": session_id, "consumer_id": consumer_id,
                            "event_offset": current_offset, "event_id": current[1],
                            "updated_at": current[2], "cursor_sha256": current[3], "idempotent": True}
            if current_offset != expected_offset:
                raise ForwardSessionRunnerError("event cursor changed; reread before acknowledging")
            rows = self._con.execute(
                "SELECT rowid,event_id FROM runner_events WHERE session_id=? AND rowid>? AND rowid<=? "
                "AND kind NOT IN ('preflight','calendar_plan') ORDER BY rowid",
                [session_id, expected_offset, through_offset]).fetchall()
            if (not rows or int(rows[-1][0]) != through_offset or
                    tuple(str(row[1]) for row in rows) != event_ids):
                raise ForwardSessionRunnerError("event cursor acknowledgement does not match the exact persisted prefix")
            body = {"schema": "fb.forward-event-cursor.v1", "session_id": session_id,
                    "consumer_id": consumer_id, "event_offset": through_offset,
                    "event_id": event_ids[-1], "event_ids_sha256": self._sha256(list(event_ids)),
                    "updated_at": updated_at}
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            self._con.execute(
                "INSERT INTO runner_event_cursors VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(session_id,consumer_id) DO UPDATE SET event_offset=excluded.event_offset, "
                "event_id=excluded.event_id,updated_at=excluded.updated_at,cursor_sha256=excluded.cursor_sha256",
                [session_id, consumer_id, through_offset, event_ids[-1], updated_at, digest])
            self._con.commit()
            return body | {"cursor_sha256": digest, "idempotent": False}
        except Exception:
            self._con.rollback()
            raise

    def event_cursor(self, session_id: str, consumer_id: str) -> dict[str, Any] | None:
        """Return the latest durable consumer offset, or None before the first acknowledgement."""
        row = self._con.execute(
            "SELECT event_offset,event_id,updated_at,cursor_sha256 FROM runner_event_cursors "
            "WHERE session_id=? AND consumer_id=?", [session_id, consumer_id]).fetchone()
        if row is None:
            return None
        return {"session_id": session_id, "consumer_id": consumer_id, "event_offset": int(row[0]),
                "event_id": row[1], "updated_at": row[2], "cursor_sha256": row[3]}

    def heartbeat_health(self, session_id: str, *, now: datetime | None = None,
                         stale_after: timedelta = timedelta(seconds=60)) -> dict[str, Any]:
        """Return a wall-clock health view separately from deterministic session records."""
        observed = now or capture_local_time(self.clock, label="heartbeat health cutoff")
        return self.heartbeats.snapshot(session_id, now=observed, stale_after=stale_after)

    def _append_paper_order_event(self, *, session_id: str, order_id: str, state: str,
                                  occurred_at: datetime, quantity: int, filled_quantity: int,
                                  price: str | None = None, fill_evidence_id: str | None = None,
                                  reconciliation_evidence_id: str | None = None,
                                  accounting: dict[str, Any] | None = None) -> bool:
        """Append one canonical order lifecycle event in the runner's transaction journal."""
        journal_order_id = f"{session_id}::{order_id}"
        previous = self.order_journal.replay(journal_order_id)
        if previous and (previous[-1]["state"], previous[-1]["filled_quantity"], previous[-1]["price"]) == (
                state, filled_quantity, price):
            return False
        sequence = len(previous)
        event_id_basis = json.dumps({
            "order": journal_order_id, "sequence": sequence, "state": state,
            "occurred_at": occurred_at.astimezone(timezone.utc).isoformat(),
            "quantity": quantity, "filled_quantity": filled_quantity, "price": price,
            "fill_evidence_id": fill_evidence_id,
            "reconciliation_evidence_id": reconciliation_evidence_id,
        }, sort_keys=True, separators=(",", ":"), allow_nan=False)
        event_id = hashlib.sha256(event_id_basis.encode("utf-8")).hexdigest()
        event = OrderEvent(
            journal_order_id, event_id, sequence, state, occurred_at, quantity, filled_quantity,
            price, accounting or {}, fill_evidence_id, reconciliation_evidence_id)
        try:
            return self.order_journal.append(event, commit=False)
        except OrderJournalError as exc:
            raise ForwardSessionRunnerError(f"paper order lifecycle rejected: {exc}") from exc

    def _ensure_paper_order_submitted(self, *, session_id: str, order_id: str,
                                      quantity: int, occurred_at: datetime) -> None:
        journal_order_id = f"{session_id}::{order_id}"
        history = self.order_journal.replay(journal_order_id)
        if not history:
            self._append_paper_order_event(
                session_id=session_id, order_id=order_id, state="CREATED", occurred_at=occurred_at,
                quantity=quantity, filled_quantity=0, accounting={"source": "PAPER_INTENT"})
            history = self.order_journal.replay(journal_order_id)
        if history[-1]["state"] == "CREATED":
            self._append_paper_order_event(
                session_id=session_id, order_id=order_id, state="SUBMITTED", occurred_at=occurred_at,
                quantity=quantity, filled_quantity=0, accounting={"source": "PAPER_SIMULATION_REQUEST"})
        self._con.commit()

    def _append_paper_receipt_outcome(self, *, session_id: str, order_id: str,
                                      receipt: dict[str, Any], receipt_sha256: str,
                                      occurred_at: datetime, reconciled_by: str | None = None) -> None:
        state = str(receipt["status"])
        if state not in {"FILLED", "PARTIAL", "MISSED", "REJECTED"}:
            raise ForwardSessionRunnerError("paper receipt has no canonical order outcome")
        journal_order_id = f"{session_id}::{order_id}"
        history = self.order_journal.replay(journal_order_id)
        previous_filled = int(history[-1]["filled_quantity"]) if history else 0
        filled = int(receipt["filled_quantity"])
        current_state = history[-1]["state"] if history else None
        if history:
            last_event_at = datetime.fromisoformat(history[-1]["occurred_at"])
            if occurred_at.astimezone(timezone.utc) < last_event_at:
                occurred_at = last_event_at
        reconciliation_id = None
        if current_state in {"UNKNOWN", "TIMED_OUT"}:
            basis = f"paper-order-resolution|{journal_order_id}|{reconciled_by or 'OUTBOX_DISPATCHED'}|{receipt_sha256}"
            reconciliation_id = hashlib.sha256(basis.encode("utf-8")).hexdigest()
        self._append_paper_order_event(
            session_id=session_id, order_id=order_id, state=state, occurred_at=occurred_at,
            quantity=int(receipt["requested_quantity"]), filled_quantity=filled,
            price=receipt.get("average_price"),
            fill_evidence_id=receipt_sha256 if filled > previous_filled else None,
            reconciliation_evidence_id=reconciliation_id,
            accounting={"source": "PAPER_EXECUTION_RECEIPT", "receipt_sha256": receipt_sha256,
                        "resolution_actor": reconciled_by, "physical_order_submitted": False})
        self._con.commit()
        self._record_canonical_paper_fill(
            config=self.state_store.config(session_id), session_id=session_id,
            order_id=order_id, receipt=receipt, receipt_sha256=receipt_sha256)

    def _record_canonical_paper_fill(self, *, config: ForwardRunConfig, session_id: str,
                                     order_id: str, receipt: dict[str, Any],
                                     receipt_sha256: str) -> None:
        """Atomically bind observed paper fills to the canonical book and active reservation."""
        filled_quantity = int(receipt.get("filled_quantity", 0))
        if filled_quantity <= 0:
            return
        from financial_brain.portfolio.canonical_ledger import (
            AssetClass,
            EventKind as PortfolioEventKind,
            PortfolioEvent,
        )

        intent_row = self._con.execute(
            "SELECT request_json FROM paper_intents WHERE session_id=? AND order_id=?",
            [session_id, order_id],
        ).fetchone()
        if intent_row is None:
            raise ForwardSessionRunnerError("paper fill has no durable intent for canonical position booking")
        intent = json.loads(intent_row[0])
        market_event = self._con.execute(
            "SELECT event_json FROM runner_events WHERE session_id=? AND event_id=?",
            [session_id, intent["event_id"]],
        ).fetchone()
        if market_event is None:
            raise ForwardSessionRunnerError("paper fill's source market event is missing")
        instrument = str(json.loads(market_event[0])["instrument_id"])
        position_rules = config.constraints.get("position_accounting", {})
        if not isinstance(position_rules, dict) or not isinstance(position_rules.get(instrument, {}), dict):
            raise ForwardSessionRunnerError("position_accounting must map instruments to canonical asset metadata")
        explicit = position_rules.get(instrument, {})
        unit = str(intent.get("quantity_unit", "UNSPECIFIED"))
        asset_by_unit = {"SHARES": AssetClass.EQUITY, "ETF_UNITS": AssetClass.ETF,
                         "OPTION_CONTRACTS": AssetClass.OPTION,
                         "FUTURES_CONTRACTS": AssetClass.FUTURE}
        if unit not in asset_by_unit:
            raise ForwardSessionRunnerError(
                f"canonical paper position ledger does not support quantity unit {unit!r}")
        asset_class = AssetClass(str(explicit.get("asset_class", asset_by_unit[unit].value)))
        if asset_class is not asset_by_unit[unit]:
            raise ForwardSessionRunnerError("position asset class conflicts with instrument quantity unit")
        currency = str(explicit.get("currency", "INR" if instrument.startswith(("NSE:", "NFO:")) else ""))
        if not currency:
            raise ForwardSessionRunnerError("position_accounting requires currency outside NSE/NFO instruments")
        if unit in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"} and "multiplier" not in explicit:
            raise ForwardSessionRunnerError(
                "derivative position_accounting requires an explicit contract multiplier")
        multiplier = Decimal(str(explicit.get("multiplier", "1")))
        try:
            fill = PortfolioEvent(
                account_id=config.ledger_id, sleeve_id=config.cohort,
                source_system="FORWARD_PAPER", source_event_id=f"{session_id}:{order_id}:fill",
                source_sha256=receipt_sha256, event_kind=PortfolioEventKind.FILL,
                occurred_at=str(receipt["simulated_at"]), currency=currency,
                asset_class=asset_class, instrument_id=instrument,
                side=str(intent["side"]), position_action=str(intent["side"]),
                quantity=filled_quantity, price=str(receipt["average_price"]), multiplier=multiplier,
                evidence_class="LOCAL_PAPER",
                metadata={"session_id": session_id, "order_id": order_id,
                          "decision_id": str(intent["decision_id"]),
                          "reservation_id": f"{session_id}::{order_id}",
                          "execution_receipt_sha256": receipt_sha256,
                          "transaction_cost_attribution_sha256": (
                              receipt.get("transaction_cost_attribution", {}).get("attribution_sha256")
                              if isinstance(receipt.get("transaction_cost_attribution"), dict) else None),
                          "simulation_fidelity": receipt.get("simulation_fidelity")},
            )
            fee = None
            if "charges_inr" in receipt:
                charges = Decimal(str(receipt["charges_inr"]))
                cost_items = receipt.get("cost_items")
                if not charges.is_finite() or charges < 0 or not isinstance(cost_items, list) or not cost_items:
                    raise ForwardSessionRunnerError(
                        "paper charges require a finite non-negative total and itemized cost evidence")
                if any(not isinstance(item, dict) or "total" not in item for item in cost_items):
                    raise ForwardSessionRunnerError("each paper cost item must include an itemized total")
                itemized_total = sum((Decimal(str(item["total"])) for item in cost_items), Decimal(0))
                if itemized_total != charges:
                    raise ForwardSessionRunnerError("paper charge total does not reconcile to cost items")
                if charges:
                    fee = PortfolioEvent(
                        account_id=config.ledger_id, sleeve_id=config.cohort,
                        source_system="FORWARD_PAPER", source_event_id=f"{session_id}:{order_id}:fees",
                        source_sha256=receipt_sha256, event_kind=PortfolioEventKind.FEE,
                        occurred_at=str(receipt["simulated_at"]), currency=currency,
                        cash_delta=-charges, evidence_class="LOCAL_PAPER",
                        metadata={"session_id": session_id, "order_id": order_id,
                                  "fill_event_id": f"{session_id}:{order_id}:fill",
                                  "execution_receipt_sha256": receipt_sha256,
                                  "transaction_cost_attribution_sha256": (
                                      receipt.get("transaction_cost_attribution", {}).get("attribution_sha256")
                                      if isinstance(receipt.get("transaction_cost_attribution"), dict) else None),
                                  "charges_inr": format(charges, "f"), "cost_items": cost_items,
                                  "cost_fidelity": receipt.get("cost_fidelity")},
                    )
            reservation_ledger = DurableReservationLedger(self.journal_path)
            reservation_ledger.record_paper_fill(
                reservation_id=f"{session_id}::{order_id}", fill=fill, fee=fee)
        except (KeyError, TypeError, ValueError, InvalidOperation, ReservationError) as exc:
            raise ForwardSessionRunnerError(f"canonical paper fill transfer failed: {exc}") from exc

    def arm_paper_oco(self, *, session_id: str, group_id: str, stop_order_id: str,
                      target_order_id: str, occurred_at: datetime, evidence_id: str) -> Any:
        """Arm a durable OCO pair for this session's existing stop and target orders."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("OCO can be armed only in an OPEN paper session")
        from financial_brain.execution.oms.oco import arm_oco

        scoped_group = f"{session_id}::{group_id}"
        try:
            result = arm_oco(
                self.order_journal, group_id=scoped_group,
                stop_order_id=f"{session_id}::{stop_order_id}",
                target_order_id=f"{session_id}::{target_order_id}",
                occurred_at=occurred_at, evidence_id=evidence_id,
            )
        except Exception as exc:
            raise ForwardSessionRunnerError(f"paper OCO arm failed: {exc}") from exc
        if result.event != "REPLAY":
            self._append_audit("paper_oco", session_id, result.event_id, occurred_at,
                               {"event": result.event, "group_id": scoped_group,
                                "stop_order_id": stop_order_id, "target_order_id": target_order_id,
                                "evidence_id": evidence_id})
            self._con.commit()
        return result

    def resolve_paper_oco_fill(self, *, session_id: str, group_id: str,
                               triggered_order_id: str, fill_event_id: str,
                               occurred_at: datetime, reconciliation_evidence_id: str) -> Any:
        """Request sibling cancellation or confirm the late-fill race from journal state."""
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("OCO fill resolution requires an OPEN paper session")
        from financial_brain.execution.oms.oco import resolve_oco_fill

        scoped_group = f"{session_id}::{group_id}"
        try:
            result = resolve_oco_fill(
                self.order_journal, group_id=scoped_group,
                triggered_order_id=f"{session_id}::{triggered_order_id}",
                fill_event_id=fill_event_id, occurred_at=occurred_at,
                reconciliation_evidence_id=reconciliation_evidence_id,
            )
        except Exception as exc:
            raise ForwardSessionRunnerError(f"paper OCO fill resolution failed: {exc}") from exc
        if result.event != "REPLAY":
            self._append_audit("paper_oco", session_id, result.event_id, occurred_at,
                               {"event": result.event, "group_id": scoped_group,
                                "triggered_order_id": triggered_order_id,
                                "fill_event_id": fill_event_id,
                                "sibling_state": result.sibling_state,
                                "warning": result.warning,
                                "reconciliation_evidence_id": reconciliation_evidence_id})
            self._con.commit()
        return result

    def source_event(self, session_id: str, event_id: str) -> tuple[MarketEvent, str]:
        """Return one normalized journal event and its immutable row digest."""
        row = self._con.execute("SELECT event_json, event_sha256 FROM runner_events "
                                "WHERE session_id=? AND event_id=?", [session_id, event_id]).fetchone()
        if row is None:
            raise ForwardSessionRunnerError("source event is absent from the session journal")
        return MarketEvent.from_dict(json.loads(row[0])), str(row[1])

    def rebuild_materialized_views(self, session_id: str) -> None:
        """Rebuild query tables for a day from the immutable append-only audit log."""
        audit = [(row["kind"], json.dumps(row["record"], sort_keys=True, separators=(",", ":"),
                                           allow_nan=False))
                 for row in self.durable.audit_records(session_id)]
        if not audit:
            raise ForwardSessionRunnerError("cannot rebuild session views without canonical audit events")
        self._con.commit()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            for table in ("runner_events", "runner_decisions", "runner_risk_verdicts",
                          "runner_decision_manifests",
                          "runner_data_rejections", "paper_intents", "paper_execution_receipts",
                          "runner_session_reports"):
                self._con.execute(f"DELETE FROM {table} WHERE session_id=?", [session_id])
            for kind, encoded in audit:
                body = json.loads(encoded)
                # Provenance belongs to the immutable audit envelope. Materialized rows keep
                # their original contracts so replay/rebuild remains byte-equivalent.
                materialized = {key: value for key, value in body.items() if key != "provenance"}
                if kind in {"preflight", "calendar_plan"}:
                    event_id = f"{session_id}:{kind}"
                    digest = self._sha256(body)
                    self._con.execute("INSERT INTO runner_events "
                                      "(session_id,event_id,kind,available_at,event_sha256,event_json) "
                                      "VALUES (?,?,?,?,?,?)",
                                      [session_id, event_id, kind, body["occurred_at"], digest, encoded])
                elif kind == "market_event":
                    event = body["event"]
                    self._con.execute("INSERT INTO runner_events "
                                      "(session_id,event_id,kind,available_at,ingested_at,ingest_clock_source,"
                                      "event_sha256,event_json) VALUES (?,?,?,?,?,?,?,?)",
                                      [session_id, event["event_id"], event["kind"], event["available_at"],
                                       body["ingested_at"], body["ingest_clock_source"],
                                       body["event_sha256"], json.dumps(event, sort_keys=True,
                                       separators=(",", ":"), allow_nan=False)])
                elif kind == "decision":
                    encoded_body = json.dumps(materialized, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    self._con.execute("INSERT INTO runner_decisions VALUES (?,?,?,?,?,?,?)",
                                      [session_id, materialized["decision_id"], materialized["strategy_id"],
                                       materialized["outcome"], materialized["decided_at"],
                                       self._sha256(materialized), encoded_body])
                elif kind == "risk_verdict":
                    self._con.execute("INSERT INTO runner_risk_verdicts VALUES (?,?,?,?,?,?)",
                                      [session_id, materialized["decision_id"], materialized["verdict_id"],
                                       int(materialized["allowed"]), self._sha256(materialized),
                                       json.dumps(materialized, sort_keys=True, separators=(",", ":"), allow_nan=False)])
                elif kind == "decision_manifest":
                    manifest_json = json.dumps(body["manifest"], sort_keys=True,
                                               separators=(",", ":"), allow_nan=False)
                    self._con.execute("INSERT INTO runner_decision_manifests VALUES (?,?,?,?)",
                                      [session_id, body["decision_id"], body["manifest_sha256"], manifest_json])
                elif kind == "data_rejection":
                    self._con.execute("INSERT INTO runner_data_rejections VALUES (?,?,?,?)",
                                      [session_id, body["rejection_id"], self._sha256(body), encoded])
                elif kind == "paper_intent":
                    request = materialized
                    request_json = json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    request_hash = self._sha256(request)
                    self._con.execute("INSERT INTO paper_intents VALUES (?,?,?,?,?,?)",
                                      [session_id, request["order_id"], request["decision_id"],
                                       request["event_id"], request_hash, request_json])
                elif kind == "execution_receipt":
                    encoded_body = json.dumps(materialized, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    self._con.execute("INSERT INTO paper_execution_receipts VALUES (?,?,?,?)",
                                      [session_id, materialized["order_id"], self._sha256(materialized), encoded_body])
                elif kind == "session_report":
                    encoded_body = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    self._con.execute("INSERT INTO runner_session_reports VALUES (?,?,?,?)",
                                      [session_id, body["status"], body["report_sha256"], encoded_body])
            self._con.commit()
        except Exception:
            self._con.rollback()
            raise

    def _rebuild_accounting(self, session_id: str, events: list[dict[str, Any]],
                            intents: list[dict[str, Any]], receipts: list[dict[str, Any]]) -> dict[str, Any]:
        from financial_brain.forward_edge.paper_accounting import rebuild_paper_accounting

        config = self.state_store.config(session_id)
        account_sessions: list[tuple[str, ForwardRunConfig]] = []
        for candidate_id in self.state_store.session_ids():
            candidate = self.state_store.config(candidate_id)
            if candidate.ledger_id != config.ledger_id:
                continue
            # Later trading dates must not change an earlier session's frozen accounting.
            if candidate.exchange_date < config.exchange_date or candidate_id == session_id:
                account_sessions.append((candidate_id, candidate))
        account_sessions.sort(key=lambda row: (row[1].exchange_date, row[0]))
        if any(candidate.capital != config.capital for _, candidate in account_sessions):
            raise ForwardSessionRunnerError("sessions sharing a paper ledger must use identical opening capital")
        if len(account_sessions) > 1:
            all_events: list[dict[str, Any]] = []
            all_intents: list[dict[str, Any]] = []
            all_receipts: list[dict[str, Any]] = []
            for candidate_id, _ in account_sessions:
                for (encoded,) in self._con.execute(
                        "SELECT event_json FROM runner_events WHERE session_id=? "
                        "AND kind NOT IN ('preflight','calendar_plan') ORDER BY available_at,event_id",
                        [candidate_id]).fetchall():
                    event = json.loads(encoded)
                    event["accounting_event_id"] = f"{candidate_id}:{event['event_id']}"
                    all_events.append(event)
                for (encoded,) in self._con.execute(
                        "SELECT request_json FROM paper_intents WHERE session_id=? ORDER BY rowid",
                        [candidate_id]).fetchall():
                    intent = json.loads(encoded)
                    intent["accounting_order_id"] = f"{candidate_id}:{intent['order_id']}"
                    intent["accounting_event_id"] = f"{candidate_id}:{intent['event_id']}"
                    all_intents.append(intent)
                for (encoded,) in self._con.execute(
                        "SELECT receipt_json FROM paper_execution_receipts WHERE session_id=? ORDER BY rowid",
                        [candidate_id]).fetchall():
                    receipt = json.loads(encoded)
                    receipt["accounting_order_id"] = f"{candidate_id}:{receipt['order_id']}"
                    all_receipts.append(receipt)
            events, intents, receipts = all_events, all_intents, all_receipts
        return rebuild_paper_accounting(account_id=config.ledger_id, capital=Decimal(config.capital),
                                        events=events, intents=intents, receipts=receipts)

    def checkpoint(self, session_id: str, *, phase: str, now: datetime | None = None) -> dict[str, Any]:
        """Atomically freeze one START or END journal, outbox, and accounting snapshot."""
        phase = phase.strip().upper()
        if phase not in {"START", "END"}:
            raise ForwardSessionRunnerError("checkpoint phase must be START or END")
        now = now or capture_local_time(self.clock, label="checkpoint timestamp")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ForwardSessionRunnerError("checkpoint timestamp must be timezone aware")
        checkpoint_id = f"{session_id}:{phase.lower()}"
        self._con.execute("BEGIN IMMEDIATE")
        try:
            existing = self._con.execute("SELECT checkpoint_sha256, checkpoint_json FROM runner_checkpoints "
                                         "WHERE session_id=? AND checkpoint_id=?",
                                         [session_id, checkpoint_id]).fetchone()
            if existing and phase == "START":
                result = json.loads(existing[1]) | {"checkpoint_sha256": existing[0]}
                self._con.commit()
                return result
            state = self.state_store.state(session_id)
            records = self.records(session_id)
            if phase == "START" and any(
                    records[name] for name in ("events", "decisions", "intents", "execution_receipts")):
                raise ForwardSessionRunnerError("START checkpoint must precede market events and decisions")
            if phase == "END" and state not in {
                    SessionState.CLOSED, SessionState.NO_TRADE, SessionState.INCOMPLETE}:
                raise ForwardSessionRunnerError("END checkpoint requires a terminal session state")
            outbox_rows = [{"key": row[0], "state": row[1], "reconciled_by": row[2]}
                           for row in self._con.execute(
                               "SELECT key, state, reconciled_by FROM outbox "
                               "WHERE key LIKE ? ORDER BY key", [f"paper:{session_id}:%"]).fetchall()]
            hashes = {name: self._sha256(records[name])
                      for name in ("events", "decisions", "decision_manifests", "lifecycle", "intents",
                                   "execution_receipts")}
            hashes["accounting"] = self._sha256(records["accounting"])
            hashes["ledger"] = str(records["accounting"]["ledger_sha256"])
            hashes["outbox"] = self._sha256(outbox_rows)
            learning_outbox = [{"trial_id": row[0], "event_id": row[1], "event_sha256": row[2],
                                "delivered": bool(row[3]), "lifecycle_event_sha256": row[4]}
                               for row in self._con.execute(
                                   "SELECT trial_id,event_id,event_sha256,delivered,lifecycle_event_sha256 "
                                   "FROM learning_lifecycle_outbox WHERE session_id=?", [session_id]).fetchall()]
            hashes["learning_lifecycle_outbox"] = self._sha256(learning_outbox)
            hashes["event_cursors"] = self._event_cursors_hash(session_id)
            if existing:
                prior = json.loads(existing[1])
                prior_hashes = prior.get("record_hashes", {})
                legacy_hashes = {key: value for key, value in hashes.items()
                                 if key not in {"event_cursors", "learning_lifecycle_outbox"}}
                if (prior.get("session_state") != state.value or
                        prior_hashes not in (hashes, legacy_hashes)):
                    raise ForwardSessionRunnerError(
                        "END checkpoint ID already contains different immutable evidence")
                self._con.commit()
                return prior | {"checkpoint_sha256": existing[0]}
            unresolved = any(row["state"] in {"PENDING", "UNKNOWN"} for row in outbox_rows)
            config = self.state_store.config(session_id)
            accounting = records["accounting"]
            costs_bound = (config.constraints.get("cost_schedule") is None or
                           accounting["filled_order_count"] == 0 or
                           accounting["status"] == "RECONCILED_NET")
            ledger_bound = accounting["status"] in {"RECONCILED_GROSS", "RECONCILED_NET"} \
                and not unresolved and costs_bound
            body = {"schema": "fb.forward-session-checkpoint.v1", "session_id": session_id,
                    "checkpoint_id": checkpoint_id, "phase": phase,
                    "captured_at": now.astimezone(timezone.utc).isoformat(),
                    "session_state": state.value, "record_hashes": hashes,
                    "ledger_sha256": records["accounting"]["ledger_sha256"],
                    "ledger_status": records["accounting"]["status"],
                    "atomic_with_ledger": ledger_bound}
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            self._con.execute("INSERT INTO runner_checkpoints VALUES (?, ?, ?, ?, ?)",
                              [session_id, checkpoint_id, phase, digest, canonical])
            self._con.commit()
            return body | {"checkpoint_sha256": digest}
        except Exception:
            self._con.rollback()
            raise

    def verify_checkpoint(self, session_id: str, checkpoint_id: str) -> dict[str, Any]:
        """Verify immutable checkpoint bytes and, for END, compare them with current journal contents."""
        row = self._con.execute("SELECT phase, checkpoint_sha256, checkpoint_json FROM runner_checkpoints "
                                "WHERE session_id=? AND checkpoint_id=?",
                                [session_id, checkpoint_id]).fetchone()
        if row is None:
            raise ForwardSessionRunnerError("unknown checkpoint")
        phase, expected_digest, encoded = row
        actual_digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        body = json.loads(encoded)
        immutable_ok = actual_digest == expected_digest
        current_ok: bool | None = None
        if phase == "END" and immutable_ok:
            current = self._checkpoint_hashes(session_id)
            checkpoint_hashes = body.get("record_hashes", {})
            if "event_cursors" not in checkpoint_hashes:
                current.pop("event_cursors", None)
            if "learning_lifecycle_outbox" not in checkpoint_hashes:
                current.pop("learning_lifecycle_outbox", None)
            current_ok = current == checkpoint_hashes
        return {"session_id": session_id, "checkpoint_id": checkpoint_id,
                "immutable_evidence_valid": immutable_ok, "current_records_match": current_ok,
                "ledger_sha256": body["ledger_sha256"], "ledger_status": body["ledger_status"],
                "verification_complete": immutable_ok and current_ok is True and
                body["ledger_sha256"] is not None and body["atomic_with_ledger"] is True}

    def _checkpoint_hashes(self, session_id: str) -> dict[str, str]:
        records = self.records(session_id)
        hashes = {name: self._sha256(records[name])
                  for name in ("events", "decisions", "decision_manifests", "lifecycle", "intents",
                               "execution_receipts")}
        hashes["accounting"] = self._sha256(records["accounting"])
        hashes["ledger"] = str(records["accounting"]["ledger_sha256"])
        outbox_rows = [{"key": row[0], "state": row[1], "reconciled_by": row[2]}
                       for row in self._con.execute(
                           "SELECT key, state, reconciled_by FROM outbox "
                           "WHERE key LIKE ? ORDER BY key", [f"paper:{session_id}:%"]).fetchall()]
        hashes["outbox"] = self._sha256(outbox_rows)
        learning_outbox = [{"trial_id": row[0], "event_id": row[1], "event_sha256": row[2],
                            "delivered": bool(row[3]), "lifecycle_event_sha256": row[4]}
                           for row in self._con.execute(
                               "SELECT trial_id,event_id,event_sha256,delivered,lifecycle_event_sha256 "
                               "FROM learning_lifecycle_outbox WHERE session_id=?", [session_id]).fetchall()]
        hashes["learning_lifecycle_outbox"] = self._sha256(learning_outbox)
        hashes["event_cursors"] = self._event_cursors_hash(session_id)
        return hashes

    def _event_cursors_hash(self, session_id: str) -> str:
        cursors = [{"consumer_id": row[0], "event_offset": int(row[1]), "event_id": row[2],
                    "updated_at": row[3], "cursor_sha256": row[4]}
                   for row in self._con.execute(
                       "SELECT consumer_id,event_offset,event_id,updated_at,cursor_sha256 "
                       "FROM runner_event_cursors WHERE session_id=? ORDER BY consumer_id",
                       [session_id]).fetchall()]
        return self._sha256(cursors)

    @staticmethod
    def _sha256(value: Any) -> str:
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _instrument_halted(self, session_id: str, instrument_id: str, at: datetime) -> bool:
        """Fail closed when the latest available halt state is HALTED."""
        cutoff = at.astimezone(timezone.utc).isoformat()
        rows = self._con.execute(
            "SELECT event_json FROM runner_events WHERE session_id=? AND kind=? AND available_at<=? "
            "ORDER BY available_at, event_id", [session_id, EventKind.HALT.value, cutoff]).fetchall()
        relevant = [MarketEvent.from_dict(json.loads(row[0])) for row in rows]
        relevant = [event for event in relevant if event.instrument_id == instrument_id]
        if not relevant:
            return False
        latest_at = max(event.available_at for event in relevant)
        latest_states = {str(event.payload["status"]) for event in relevant if event.available_at == latest_at}
        return "HALTED" in latest_states

    def execute_paper_intent(self, *, session_id: str, order_id: str, decision_id: str,
                             event_id: str, side: str, quantity: int | WholeUnits,
                             limit_price: Decimal | Price, tick_size: Decimal | Price,
                             freeze_limit: int, slice_size: int,
                             adverse_slippage_bps: Decimal | BasisPoints, latency_ms: int,
                             quantity_unit: str | None = None,
                             simulated_at: datetime | None = None, max_wait_ms: int | None = None,
                             price_band: tuple[Decimal | Price, Decimal | Price] | None = None,
                             passive_trade_event_ids: tuple[str, ...] = ()) -> dict[str, Any]:
        """Create one durable paper execution receipt from an eligible observed quote.

        The deterministic simulation is behind the kernel's durable outbox. A missing or
        ambiguous receipt is never retried automatically; callers must reconcile UNKNOWN.
        """
        if self.state_store.state(session_id) is not SessionState.OPEN:
            raise ForwardSessionRunnerError("paper execution is allowed only in an OPEN session")
        self._require_resolved_paper_oco(session_id)
        if not all(value.strip() for value in (order_id, decision_id, event_id)):
            raise ForwardSessionRunnerError("paper order and source decision identities are required")
        simulated_at = simulated_at or capture_local_time(self.clock, label="simulated execution timestamp")
        try:
            quantity_value = quantity.units if isinstance(quantity, WholeUnits) else quantity
            if isinstance(quantity_value, Decimal):
                if quantity_value != quantity_value.to_integral_value():
                    raise ForwardSessionRunnerError("paper order quantity must be whole units")
                quantity_value = int(quantity_value)
            for label, value in (("limit price", limit_price), ("tick size", tick_size)):
                if isinstance(value, Price) and value.currency != "INR":
                    raise ForwardSessionRunnerError(f"paper {label} must be denominated in INR")
            if price_band is not None and any(
                isinstance(value, Price) and value.currency != "INR" for value in price_band
            ):
                raise ForwardSessionRunnerError("paper price band must be denominated in INR")
            limit_value = limit_price.value if isinstance(limit_price, Price) else limit_price
            tick_value = tick_size.value if isinstance(tick_size, Price) else tick_size
            slippage_value = (adverse_slippage_bps.value
                              if isinstance(adverse_slippage_bps, BasisPoints)
                              else adverse_slippage_bps)
            band_values = tuple(
                value.value if isinstance(value, Price) else value for value in price_band
            ) if price_band is not None else None
        except UnitError as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc
        if side not in {"BUY", "SELL"} or type(quantity_value) is not int or quantity_value < 1:
            raise ForwardSessionRunnerError("paper order side or quantity is invalid")
        quantity = quantity_value
        if simulated_at.tzinfo is None or simulated_at.utcoffset() is None:
            raise ForwardSessionRunnerError("simulated execution clock must be timezone aware")
        calendar_plan = self._con.execute(
            "SELECT event_json FROM runner_events WHERE session_id=? AND kind='calendar_plan'", [session_id]
        ).fetchone()
        if calendar_plan:
            planned = json.loads(calendar_plan[0])
            if planned.get("outcome") == "OPEN":
                execution_at = simulated_at.astimezone(timezone.utc)
                session_open = datetime.fromisoformat(planned["opens_at"]).astimezone(timezone.utc)
                session_close = datetime.fromisoformat(planned["closes_at"]).astimezone(timezone.utc)
                if execution_at < session_open or execution_at >= session_close:
                    raise ForwardSessionRunnerError(
                        "paper execution time is outside the sourced exchange session cutoff")
        if latency_ms < 0:
            raise ForwardSessionRunnerError("simulated latency cannot be negative")
        if max_wait_ms is not None and (type(max_wait_ms) is not int or max_wait_ms < 0):
            raise ForwardSessionRunnerError("max_wait_ms must be a non-negative integer when configured")
        if len(set(passive_trade_event_ids)) != len(passive_trade_event_ids):
            raise ForwardSessionRunnerError("passive trade event IDs must be unique")
        try:
            limit = Decimal(limit_value)
            tick = Decimal(tick_value)
            slippage = Decimal(slippage_value)
            band = tuple(Decimal(value) for value in band_values) if band_values is not None else None
        except Exception as exc:  # noqa: BLE001 - Decimal rejects malformed numeric inputs
            raise ForwardSessionRunnerError("limit, tick, slippage and price band must be decimals") from exc
        if any(not value.is_finite() for value in (limit, tick, slippage)) or min(limit, tick) <= 0 or slippage < 0:
            raise ForwardSessionRunnerError("limit/tick must be positive and slippage non-negative")
        if band is not None and (len(band) != 2 or not all(value.is_finite() for value in band)
                                 or band[0] <= 0 or band[0] > band[1]):
            raise ForwardSessionRunnerError("price band must contain ordered positive finite bounds")
        decision_row = self._con.execute("SELECT outcome, record_json FROM runner_decisions "
                                         "WHERE session_id=? AND decision_id=?",
                                         [session_id, decision_id]).fetchone()
        if decision_row is None or decision_row[0] not in EXECUTABLE_DECISION_OUTCOMES:
            raise ForwardSessionRunnerError("paper intent requires a journaled executable decision")
        decision = json.loads(decision_row[1])
        decision_payload = decision.get("payload", {})
        is_position_close = decision_row[0] == "CLOSE_POSITION"
        if is_position_close:
            close_quantity_key = ("position_quantity" if isinstance(decision_payload, dict) and
                                  decision_payload.get("adapter") == "index-option-position-v1" else "shares")
            close_quantity_unit = (decision_payload.get("quantity_unit")
                                   if isinstance(decision_payload, dict) else None)
            if (not isinstance(decision_payload, dict) or side != "SELL"
                    or quantity != decision_payload.get(close_quantity_key)
                    or decision_payload.get("side") != "SELL"
                    or (close_quantity_key == "position_quantity" and quantity_unit != close_quantity_unit)):
                raise ForwardSessionRunnerError(
                    "position-close execution must sell exactly the frozen open-position quantity"
                )
        candidate_intent = decision_payload.get("candidate_intent") if isinstance(decision_payload, dict) else None
        config = self.state_store.config(session_id)
        self._ensure_learning_shadow(session_id, config, simulated_at)
        if decision_row[0] == "TRADE":
            self._require_live_session_latch(session_id, config, simulated_at)
        if not is_position_close:
            try:
                self.incident_lifecycle.require_strategy_enabled(config.strategy_sha256)
            except IncidentLifecycleError as exc:
                raise ForwardSessionRunnerError(f"paper strategy blocked by incident policy: {exc}") from exc
        configured_max_wait_ms = config.constraints.get("max_order_wait_ms")
        if configured_max_wait_ms is not None and (
                type(configured_max_wait_ms) is not int or configured_max_wait_ms < 0):
            raise ForwardSessionRunnerError("frozen max_order_wait_ms must be a non-negative integer")
        if max_wait_ms is None:
            if configured_max_wait_ms is None:
                raise ForwardSessionRunnerError(
                    "paper order requires an explicit bounded max_wait_ms or frozen max_order_wait_ms")
            max_wait_ms = configured_max_wait_ms
        elif configured_max_wait_ms is not None and max_wait_ms > configured_max_wait_ms:
            raise ForwardSessionRunnerError("paper order max_wait_ms exceeds the frozen order-wait limit")
        forecast = decision_payload.get("expected_value_forecast") if isinstance(decision_payload, dict) else None
        if config.mode == "LIVE_PAPER" and not is_position_close:
            if not isinstance(forecast, dict):
                raise ForwardSessionRunnerError("LIVE_PAPER paper intent requires its frozen expected-value forecast")
            forecasted_at = datetime.fromisoformat(forecast["forecasted_at_utc"])
            if simulated_at.astimezone(timezone.utc) <= forecasted_at.astimezone(timezone.utc):
                raise ForwardSessionRunnerError("expected-value forecast must precede the execution clock")
        if candidate_intent is not None:
            if not isinstance(candidate_intent, dict):
                raise ForwardSessionRunnerError("canonical candidate intent must be an object")
            try:
                candidate_reference_price = Decimal(str(candidate_intent.get("reference_price", "0")))
            except InvalidOperation as exc:
                raise ForwardSessionRunnerError("canonical candidate reference price is invalid") from exc
            if (candidate_intent.get("intent_id") != order_id
                    or candidate_intent.get("decision_id") != decision_id
                    or candidate_intent.get("side") != side
                    or candidate_intent.get("quantity") != quantity
                    or candidate_intent.get("quantity_unit") != quantity_unit
                    or candidate_reference_price != limit):
                raise ForwardSessionRunnerError("paper order differs from its canonical candidate intent")
        manifest_row = self._con.execute("SELECT manifest_sha256, manifest_json FROM runner_decision_manifests "
                                         "WHERE session_id=? AND decision_id=?",
                                         [session_id, decision_id]).fetchone()
        if manifest_row is None:
            raise ForwardSessionRunnerError("paper intent requires a canonical persisted decision manifest")
        manifest = json.loads(manifest_row[1])
        risk = self._con.execute("SELECT allowed, record_json FROM runner_risk_verdicts "
                                  "WHERE session_id=? AND decision_id=?", [session_id, decision_id]).fetchone()
        if risk is None or risk[0] != 1:
            raise ForwardSessionRunnerError("paper intent requires an explicit persisted allow risk verdict")
        if not is_position_close:
            self._require_paper_entries_enabled()
        risk_record = json.loads(risk[1])
        if simulated_at.astimezone(timezone.utc) < datetime.fromisoformat(risk_record["assessed_at"]):
            raise ForwardSessionRunnerError("simulated fill cannot precede the persisted risk assessment")
        if config.constraints.get("cost_schedule") is not None:
            if config.constraints.get("liquidity_bucket") not in {"mega", "large", "mid", "small", "micro"}:
                raise ForwardSessionRunnerError(
                    "a configured cost schedule requires an explicit valid liquidity bucket")
            schedule = self._resolved_cost_schedule(session_id)
            if manifest.get("cost_model_sha256") != schedule.digest():
                raise ForwardSessionRunnerError(
                    "decision manifest cost-model hash differs from the run's versioned cost schedule")
        event_row = self._con.execute("SELECT event_json FROM runner_events WHERE session_id=? AND event_id=?",
                                      [session_id, event_id]).fetchone()
        if event_row is None:
            raise ForwardSessionRunnerError("paper quote is absent from the session event journal")
        event = MarketEvent.from_dict(json.loads(event_row[0]))
        if is_position_close and event.instrument_id != decision_payload.get("instrument_id"):
            raise ForwardSessionRunnerError("position-close quote differs from the frozen open position instrument")
        try:
            profiles = profiles_from_constraints(config.constraints, config.instrument_universe)
            if profiles is not None:
                validate_profile_event(profiles[event.instrument_id], event, for_execution=True)
        except DataProfileError as exc:
            raise ForwardSessionRunnerError(f"instrument execution data profile rejected intent: {exc}") from exc
        if candidate_intent is not None and candidate_intent.get("symbol") != event.instrument_id:
            raise ForwardSessionRunnerError("paper quote instrument differs from the canonical candidate intent")
        if self._instrument_halted(session_id, event.instrument_id, simulated_at):
            self._record_data_rejection(
                session_id, "paper_execution_preflight", "MARKET_INSTRUMENT_HALTED", [event],
                context={"order_id": order_id, "attempt_status": "REJECTED",
                         "constraint": "MARKET_HALT"})
            raise ForwardSessionRunnerError("market instrument is halted at simulated execution time")
        if event_id in decision["input_event_ids"]:
            signal_event = event
        else:
            input_rows = self._con.execute(
                f"SELECT event_json FROM runner_events WHERE session_id=? AND event_id IN "
                f"({','.join('?' for _ in decision['input_event_ids'])}) ORDER BY available_at, event_id",
                [session_id, *decision["input_event_ids"]]).fetchall()
            signal_events = [MarketEvent.from_dict(json.loads(row[0])) for row in input_rows]
            matching = [candidate for candidate in signal_events
                        if candidate.instrument_id == event.instrument_id]
            signal_event = (matching or signal_events)[0]
        if event.available_at > simulated_at.astimezone(timezone.utc):
            raise ForwardSessionRunnerError("paper fill quote was unavailable at simulated execution time")
        execution_time = simulated_at.astimezone(timezone.utc)
        quote_age = execution_time - event.event_time.astimezone(timezone.utc)
        max_quote_age = self._max_quote_age(session_id)
        if quote_age < timedelta(0) or quote_age > timedelta(milliseconds=max_quote_age):
            current_mode = self.operating_modes.mode(session_id)
            if current_mode not in {OperatingMode.DEGRADED, OperatingMode.HALTED}:
                self.set_operating_mode(
                    session_id=session_id, mode=OperatingMode.DEGRADED,
                    event_id=f"stale-execution:{order_id}", occurred_at=execution_time,
                    reason=f"paper execution quote age {quote_age.total_seconds() * 1000:.3f}ms "
                           f"exceeds configured maximum {max_quote_age}ms")
            raise ForwardSessionRunnerError(
                f"paper fill quote exceeds configured maximum age of {max_quote_age}ms")
        selected = next((row for row in manifest["selections"]
                         if row["symbol"] == event.instrument_id), None)
        if selected is None or quantity > selected["quantity"]:
            raise ForwardSessionRunnerError("paper intent exceeds the manifest's selected instrument quantity")
        rule_data = config.constraints.get("instrument_rules")
        if not isinstance(rule_data, dict):
            raise ForwardSessionRunnerError("paper execution requires a versioned instrument rule catalogue")
        phase = event.payload.get("session_phase", config.constraints.get("session_phase"))
        if not isinstance(phase, str) or not phase.strip():
            raise ForwardSessionRunnerError("paper execution requires an explicit instrument session phase")
        try:
            rulebook = InstrumentRuleBook(rule_data)
            rule = rulebook.validate_order(
                instrument=event.instrument_id, day=config.exchange_date, session_phase=phase,
                quantity=quantity, limit_price=limit, tick_size=tick, quantity_unit=quantity_unit)
        except InstrumentRuleError as exc:
            self._record_data_rejection(
                session_id, "paper_execution_preflight", str(exc), [event],
                context={"order_id": order_id, "attempt_status": "REJECTED",
                         "constraint": "INSTRUMENT_RULE"})
            raise ForwardSessionRunnerError(str(exc)) from exc
        if freeze_limit > rule.freeze_quantity:
            raise ForwardSessionRunnerError("requested freeze limit exceeds the effective instrument rule")
        if (not is_position_close and
                rule.quantity_unit in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}
                and rule.expiry == config.exchange_date):
            expiry_policy = config.constraints.get("expiry_day_order_policy")
            if (not isinstance(expiry_policy, str)
                    or expiry_policy not in {"ALLOW", "REJECT", "UNRESOLVED"}):
                self._record_data_rejection(
                    session_id, "paper_execution_preflight", "EXPIRY_DAY_POLICY_MISSING", [event],
                    context={"order_id": order_id, "attempt_status": "UNRESOLVED",
                             "constraint": "EXPIRY_DAY_POLICY"})
                raise ForwardSessionRunnerError("expiry-day derivative order requires an explicit frozen policy")
            if expiry_policy in {"REJECT", "UNRESOLVED"}:
                attempt_status = "REJECTED" if expiry_policy == "REJECT" else "UNRESOLVED"
                self._record_data_rejection(
                    session_id, "paper_execution_preflight", f"EXPIRY_DAY_POLICY_{expiry_policy}", [event],
                    context={"order_id": order_id, "attempt_status": attempt_status,
                             "constraint": "EXPIRY_DAY_POLICY"})
                raise ForwardSessionRunnerError(f"expiry-day derivative order policy is {expiry_policy}")
        quantity_unit = rule.quantity_unit
        quote_payload = event.payload
        exchange_status = str(quote_payload.get("exchange_status", "")).strip().upper()
        if exchange_status in {"HALTED", "SUSPENDED", "CLOSED", "AUCTION_ONLY"}:
            self._record_data_rejection(
                session_id, "paper_execution_preflight", f"EXCHANGE_STATUS_{exchange_status}", [event],
                context={"order_id": order_id, "attempt_status": "REJECTED",
                         "constraint": "EXCHANGE_STATUS"})
            raise ForwardSessionRunnerError(f"exchange status {exchange_status} blocks paper execution")
        try:
            lower_circuit = (Decimal(str(quote_payload["lower_circuit_limit"]))
                             if quote_payload.get("lower_circuit_limit") is not None else None)
            upper_circuit = (Decimal(str(quote_payload["upper_circuit_limit"]))
                             if quote_payload.get("upper_circuit_limit") is not None else None)
            quoted_bid = Decimal(str(quote_payload["bid"])) if quote_payload.get("bid") is not None else None
            quoted_ask = Decimal(str(quote_payload["ask"])) if quote_payload.get("ask") is not None else None
        except (InvalidOperation, TypeError, ValueError) as exc:
            self._record_data_rejection(
                session_id, "paper_execution_preflight", "CIRCUIT_QUOTE_MALFORMED", [event],
                context={"order_id": order_id, "attempt_status": "UNRESOLVED",
                         "constraint": "CIRCUIT_LIMIT"})
            raise ForwardSessionRunnerError("circuit limits or quote prices are malformed") from exc
        if ((lower_circuit is not None and (not lower_circuit.is_finite() or lower_circuit <= 0))
                or (upper_circuit is not None and (not upper_circuit.is_finite() or upper_circuit <= 0))
                or (lower_circuit is not None and upper_circuit is not None
                    and lower_circuit >= upper_circuit)):
            self._record_data_rejection(
                session_id, "paper_execution_preflight", "CIRCUIT_LIMITS_INVALID", [event],
                context={"order_id": order_id, "attempt_status": "UNRESOLVED",
                         "constraint": "CIRCUIT_LIMIT"})
            raise ForwardSessionRunnerError("exchange circuit limits are invalid")
        circuit_reason = None
        if lower_circuit is not None and limit < lower_circuit:
            circuit_reason = "LIMIT_BELOW_LOWER_CIRCUIT"
        elif upper_circuit is not None and limit > upper_circuit:
            circuit_reason = "LIMIT_ABOVE_UPPER_CIRCUIT"
        elif (side == "BUY" and upper_circuit is not None and quoted_ask is not None
              and quoted_ask >= upper_circuit):
            circuit_reason = "BUY_LOCKED_AT_UPPER_CIRCUIT"
        elif (side == "SELL" and lower_circuit is not None and quoted_bid is not None
              and quoted_bid <= lower_circuit):
            circuit_reason = "SELL_LOCKED_AT_LOWER_CIRCUIT"
        if circuit_reason:
            self._record_data_rejection(
                session_id, "paper_execution_preflight", circuit_reason, [event],
                context={"order_id": order_id, "attempt_status": "REJECTED",
                         "constraint": "CIRCUIT_LIMIT"})
            raise ForwardSessionRunnerError(f"paper order rejected by circuit limit: {circuit_reason}")
        quote = executable_quote(event)
        if quote is None:
            self._record_data_rejection(
                session_id, "paper_execution_preflight", "TWO_SIDED_EXECUTABLE_QUOTE_UNAVAILABLE", [event],
                context={"order_id": order_id, "attempt_status": "UNRESOLVED",
                         "constraint": "MARKET_DATA"})
            raise ForwardSessionRunnerError("paper fill requires a two-sided quote with positive visible depth")
        if not event.evidence_id or re.fullmatch(r"[0-9a-f]{64}", event.evidence_id) is None:
            raise ForwardSessionRunnerError("paper fill requires an immutable SHA-256 source-payload evidence ID")
        accounting = self.records(session_id)["accounting"]
        mode = self.operating_modes.mode(session_id)
        reduces_position = (side == "SELL" and int(accounting["positions"].get(event.instrument_id, 0)) >= quantity)
        if mode is not OperatingMode.ACTIVE and not reduces_position:
            raise ForwardSessionRunnerError(
                f"risk-increasing paper intent is blocked while operating mode is {mode.value}")
        safely_reconciled_retry = (
            accounting["status"] == "INCOMPLETE"
            and not accounting["errors"]
            and accounting["unresolved_order_ids"] == [order_id]
            and self._paper_retry_reconciled_without_effect(session_id, order_id)
        )
        if accounting["status"] not in {"RECONCILED_GROSS", "RECONCILED_NET"} and not safely_reconciled_retry:
            raise ForwardSessionRunnerError("paper execution is blocked while the OMS/accounting projection is incomplete")
        instrument = event.instrument_id
        if side == "SELL" and int(accounting["positions"].get(instrument, 0)) < quantity:
            raise ForwardSessionRunnerError("paper sell exceeds reconciled long inventory")
        if side == "BUY" and Decimal(str(accounting["cash_inr"])) < limit * quantity:
            raise ForwardSessionRunnerError("paper buy exceeds reconciled available cash")
        decision_at = datetime.fromisoformat(decision["decided_at"])
        timed = create_timed_intent(decision_id=decision_id, event=signal_event, side=side, quantity=quantity,
                                    decision_time=decision_at,
                                    latency=timedelta(milliseconds=latency_ms))
        if simulated_at.astimezone(timezone.utc) < timed.earliest_fill_time:
            raise ForwardSessionRunnerError("simulated fill precedes decision plus configured latency")
        if event.available_at < timed.earliest_fill_time:
            raise ForwardSessionRunnerError("paper fill quote predates order eligibility after modeled latency")
        passive_events: list[MarketEvent] = []
        if passive_trade_event_ids:
            rows = self._con.execute(
                f"SELECT event_json FROM runner_events WHERE session_id=? AND event_id IN "
                f"({','.join('?' for _ in passive_trade_event_ids)})",
                [session_id, *passive_trade_event_ids]).fetchall()
            if len(rows) != len(passive_trade_event_ids):
                raise ForwardSessionRunnerError("passive fill references an unjournaled trade print")
            passive_events = [MarketEvent.from_dict(json.loads(row[0])) for row in rows]
            if any(trade.kind is not EventKind.TICK or trade.instrument_id != event.instrument_id
                   for trade in passive_events):
                raise ForwardSessionRunnerError("passive fills require same-instrument journaled trade ticks")
            if any(type(trade.payload.get("quantity")) is not int or trade.payload["quantity"] < 1
                   for trade in passive_events):
                raise ForwardSessionRunnerError("passive trade prints need positive integral quantities")
            if any(trade.available_at < timed.earliest_fill_time or trade.available_at >
                   simulated_at.astimezone(timezone.utc) for trade in passive_events):
                raise ForwardSessionRunnerError("passive trade print was outside the eligible execution window")
            if any(not trade.evidence_id or re.fullmatch(r"[0-9a-f]{64}", trade.evidence_id) is None
                   for trade in passive_events):
                raise ForwardSessionRunnerError("passive trade print requires immutable payload evidence")
        opposing_levels = quote["ask_levels"] if side == "BUY" else quote["bid_levels"]
        effective_rule = {"effective_from": rule.effective_from.isoformat(),
                          "tick_size": str(rule.tick_size), "lot_size": rule.lot_size,
                          "quantity_unit": rule.quantity_unit,
                          "freeze_quantity": rule.freeze_quantity, "expiry":
                          rule.expiry.isoformat() if rule.expiry else None,
                          "status": rule.status, "session_phases": sorted(rule.session_phases)}
        request = {"session_id": session_id, "order_id": order_id, "decision_id": decision_id,
                   "event_id": event_id, "instrument_id": event.instrument_id,
                   "side": side, "quantity": quantity,
                   "quantity_unit": quantity_unit,
                   "as_of": signal_event.available_at.astimezone(timezone.utc).isoformat(),
                   "first_executable_after": timed.earliest_fill_time.isoformat(),
                   "expires_at": (timed.earliest_fill_time + timedelta(milliseconds=max_wait_ms)).isoformat()
                   if max_wait_ms is not None else None,
                   "last_good_quote_age_ms": quote_age.total_seconds() * 1000,
                   "decision_manifest_sha256": manifest_row[0],
                   "instrument_rulebook_sha256": rulebook.digest,
                   "effective_instrument_rule": effective_rule,
                   "limit_price": str(limit), "tick_size": str(tick), "freeze_limit": freeze_limit,
                   "slice_size": slice_size, "adverse_slippage_bps": str(slippage),
                   "max_wait_ms": max_wait_ms,
                   "price_band": [str(value) for value in band] if band is not None else None,
                   "execution_style": "PASSIVE_LIMIT" if passive_trade_event_ids else "MARKETABLE_LIMIT",
                   "execution_method": "PASSIVE_LIMIT" if passive_trade_event_ids else "MARKETABLE_LIMIT",
                   "passive_trade_event_ids": list(passive_trade_event_ids),
                   "latency_ms": latency_ms, "earliest_fill_time": timed.earliest_fill_time.isoformat(),
                   "simulated_at": simulated_at.astimezone(timezone.utc).isoformat()}
        request_json = json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False)
        request_sha = hashlib.sha256(request_json.encode("utf-8")).hexdigest()
        existing = self._con.execute("SELECT request_sha256 FROM paper_intents WHERE session_id=? AND order_id=?",
                                     [session_id, order_id]).fetchone()
        if existing and existing[0] != request_sha:
            raise ForwardSessionRunnerError("order ID reused with different paper intent")
        if not existing:
            self._reserve_paper_intent(
                config=config, session_id=session_id, order_id=order_id, desk_id=config.cohort,
                instrument=event.instrument_id, side=side, quantity=quantity,
                quantity_unit=quantity_unit, limit_price=limit,
                cost_buffer=self._paper_cost_buffer(
                    session_id=session_id, request=request, config=config, quantity=quantity,
                    quantity_unit=quantity_unit, limit_price=limit, opposing_levels=opposing_levels),
                created_at=simulated_at, source_sha256=request_sha,
            )
            self._con.execute("INSERT INTO paper_intents VALUES (?, ?, ?, ?, ?, ?)",
                              [session_id, order_id, decision_id, event_id, request_sha, request_json])
            self._append_audit("paper_intent", session_id, order_id, simulated_at,
                               {**request, "provenance": self.provenance})
            self._con.commit()
        self._ensure_paper_order_submitted(session_id=session_id, order_id=order_id,
                                           quantity=quantity, occurred_at=simulated_at)

        def persist_simulation() -> None:
            deadline = (timed.earliest_fill_time + timedelta(milliseconds=max_wait_ms)
                        if max_wait_ms is not None else None)
            if deadline is not None and (
                    event.available_at > deadline or simulated_at.astimezone(timezone.utc) > deadline):
                scenario = ScenarioFill("MISSED", quantity, 0, 0, None, (),
                                        "FIRST_QUOTE_AFTER_MAX_WAIT", slippage)
            elif passive_trade_event_ids:
                prints = tuple((Decimal(str(trade.payload["price"])), int(trade.payload.get("quantity", 0)))
                               for trade in sorted(passive_events, key=lambda row: row.available_at))
                scenario = evaluate_passive_scenario(
                    side=side, quantity=quantity, limit_price=limit, tick_size=tick,
                    freeze_limit=freeze_limit, slice_size=slice_size, adverse_slippage_bps=slippage,
                    trade_prints=prints, price_band=band)
            else:
                scenario = evaluate_depth_scenario(
                    side=side, quantity=quantity, levels=opposing_levels,
                    limit_price=limit, tick_size=tick, freeze_limit=freeze_limit,
                    slice_size=slice_size, adverse_slippage_bps=slippage,
                    price_band=band)
            body = {"session_id": session_id, "order_id": order_id, "status": scenario.status,
                    "side": request["side"],
                    "requested_quantity": scenario.requested_quantity,
                    "quantity_unit": quantity_unit,
                    "filled_quantity": scenario.filled_quantity, "inventory_delta": scenario.inventory_delta,
                    "average_price": str(scenario.average_price) if scenario.average_price is not None else None,
                    "child_quantities": list(scenario.child_quantities), "reject_reason": scenario.reject_reason,
                    "adverse_slippage_bps": str(scenario.adverse_slippage_bps),
                    "instrument_rulebook_sha256": rulebook.digest,
                    "effective_instrument_rule": effective_rule,
                    "quote_event_id": event_id, "source": event.source,
                    "simulation_fidelity": "OBSERVED_TRADE_SIM" if passive_trade_event_ids
                        else "OBSERVED_QUOTE_SIM",
                    "quote_provenance": {
                        "event_id": event.event_id, "event_sha256": event.sha256(),
                        "event_kind": event.kind.value, "exchange": event.venue,
                        "source": event.source, "evidence_id": event.evidence_id,
                        "event_time_utc": event.event_time.isoformat(),
                        "received_at_utc": event.received_at.isoformat(),
                        "available_at_utc": event.available_at.isoformat(),
                        "bid": str(quote["bid"]), "ask": str(quote["ask"]),
                        "bid_quantity": quote["bid_quantity"], "ask_quantity": quote["ask_quantity"],
                        "bid_levels": [[str(price), amount] for price, amount in quote["bid_levels"]],
                        "ask_levels": [[str(price), amount] for price, amount in quote["ask_levels"]],
                    },
                    "trade_provenance": [{
                        "event_id": trade.event_id, "event_sha256": trade.sha256(),
                        "exchange": trade.venue, "source": trade.source,
                        "evidence_id": trade.evidence_id,
                        "event_time_utc": trade.event_time.isoformat(),
                        "received_at_utc": trade.received_at.isoformat(),
                        "available_at_utc": trade.available_at.isoformat(),
                    } for trade in passive_events],
                    "execution_style": request["execution_style"],
                    "execution_evidence_event_ids": [event_id, *passive_trade_event_ids],
                    "depth_match_mode": "PASSIVE_TRADE_PRINTS" if passive_trade_event_ids
                        else "OBSERVED_OPPOSING_BOOK_LEVELS",
                    "visible_depth_fills": [] if passive_trade_event_ids else [
                        {"price": str(price), "quantity": level_quantity}
                        for price, level_quantity in scenario.level_fills],
                    "observed_opposing_depth_quantity": None if passive_trade_event_ids else sum(
                        level_quantity for _price, level_quantity in opposing_levels),
                    "max_wait_ms": max_wait_ms,
                    "simulated_at": simulated_at.astimezone(timezone.utc).isoformat(),
                    "physical_order_submitted": False}
            if scenario.filled_quantity:
                self._attach_cost_evidence(session_id, request, body, price=scenario.average_price,
                                           filled_quantity=scenario.filled_quantity)
                decision_at = datetime.fromisoformat(decision["decided_at"])
                if body.get("cost_items") and signal_event.kind is EventKind.QUOTE:
                    try:
                        body["transaction_cost_attribution"] = attribute_transaction_costs(
                            decision_quote=signal_event, arrival_quote=event,
                            decision_at=decision_at, fill_receipt=body)
                        body["transaction_cost_attribution_status"] = "RECONCILED"
                    except TransactionCostAttributionError as exc:
                        body["transaction_cost_attribution_status"] = "UNAVAILABLE_EVIDENCE_GAP"
                        body["transaction_cost_attribution_reason"] = str(exc)
                elif not body.get("cost_items"):
                    body["transaction_cost_attribution_status"] = "UNAVAILABLE_ITEMIZED_FEES"
                else:
                    body["transaction_cost_attribution_status"] = "UNAVAILABLE_DECISION_QUOTE"
            from financial_brain.forward_edge.simulator_invariants import (
                SimulatorInvariantError, validate_simulated_receipt,
            )
            try:
                body["simulator_invariants"] = validate_simulated_receipt(
                    request=request, receipt=body,
                    cash_before_inr=Decimal(str(accounting["cash_inr"])),
                    position_before=int(accounting["positions"].get(instrument, 0)),
                    session_date=config.exchange_date,
                    cost_schedule_configured=config.constraints.get("cost_schedule") is not None,
                )
            except SimulatorInvariantError as exc:
                raise ForwardSessionRunnerError(f"paper simulation invariant rejected receipt: {exc}") from exc
            self._persist_paper_receipt(session_id, order_id, body, commit=False)

        outbox = self._outbox_kernel()
        from financial_brain.kernel.events import UnknownOutcome

        try:
            try:
                outbox.side_effect(f"paper:{session_id}:{order_id}", persist_simulation)
            except UnknownOutcome:
                self._append_paper_order_event(
                    session_id=session_id, order_id=order_id, state="UNKNOWN",
                    occurred_at=simulated_at, quantity=quantity, filled_quantity=0,
                    accounting={"source": "DURABLE_OUTBOX", "outcome": "UNKNOWN"})
                self._con.commit()
                raise
        finally:
            outbox.close()
        receipt_row = self._con.execute("SELECT receipt_json, receipt_sha256 FROM paper_execution_receipts "
                                    "WHERE session_id=? AND order_id=?", [session_id, order_id]).fetchone()
        if receipt_row is None:
            raise ForwardSessionRunnerError("outbox acknowledged without a persisted simulation receipt")
        receipt = json.loads(receipt_row[0])
        self._append_paper_receipt_outcome(
            session_id=session_id, order_id=order_id, receipt=receipt, receipt_sha256=receipt_row[1],
            occurred_at=datetime.fromisoformat(receipt["simulated_at"]))
        self._release_nonfilled_paper_reservation(
            config=config, session_id=session_id, order_id=order_id,
            receipt=receipt, receipt_sha256=str(receipt_row[1]),
        )
        return receipt

    def _reservation_setup(self, config: ForwardRunConfig) -> tuple[DurableReservationLedger,
                                                                     ReservationPolicy]:
        """Load the frozen account policy required before every paper intent."""
        raw = config.constraints.get("reservation_policy")
        if raw is None:
            raise ForwardSessionRunnerError(
                "paper intent requires a frozen account reservation_policy with explicit resource limits")
        if not isinstance(raw, dict):
            raise ForwardSessionRunnerError("reservation_policy must be a frozen configuration object")
        try:
            frozen_at = datetime.fromisoformat(str(raw["frozen_at"]))
            policy = ReservationPolicy(
                account_id=config.ledger_id,
                version=str(raw["version"]),
                frozen_at=frozen_at,
                limits={str(key): Decimal(str(value)) for key, value in raw["limits"].items()},
                source_sha256=str(raw["source_sha256"]),
            )
            # Reuse the runner journal's SQLite file so its existing durability and
            # backup boundary also covers reservation receipts.
            ledger = DurableReservationLedger(self.journal_path)
        except (KeyError, TypeError, ValueError, InvalidOperation, ReservationError) as exc:
            raise ForwardSessionRunnerError(f"invalid frozen paper reservation policy: {exc}") from exc
        return ledger, policy

    def _reserve_paper_intent(self, *, config: ForwardRunConfig, session_id: str, order_id: str,
                              desk_id: str, instrument: str, side: str, quantity: int,
                              quantity_unit: str, limit_price: Decimal, cost_buffer: Decimal,
                              created_at: datetime,
                              source_sha256: str) -> None:
        setup = self._reservation_setup(config)
        ledger, policy = setup
        resource_amounts: dict[str, Decimal] = {}
        resource_amounts[f"INSTRUMENT_QUANTITY:{instrument}"] = Decimal(quantity)
        multiplier = Decimal("1")
        if quantity_unit in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}:
            metadata = config.constraints.get("position_accounting", {})
            instrument_metadata = metadata.get(instrument) if isinstance(metadata, dict) else None
            if not isinstance(instrument_metadata, dict) or "multiplier" not in instrument_metadata:
                raise ForwardSessionRunnerError(
                    "derivative paper intent requires explicit position_accounting contract multiplier")
            try:
                multiplier = Decimal(str(instrument_metadata["multiplier"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ForwardSessionRunnerError("derivative contract multiplier must be a positive decimal") from exc
            if not multiplier.is_finite() or multiplier <= 0:
                raise ForwardSessionRunnerError("derivative contract multiplier must be a positive decimal")
        if side == "BUY" and quantity_unit == "FUTURES_CONTRACTS":
            # Futures entry reserves supplied margin and risk capital, never full notional.
            pass
        elif side == "BUY":
            cash_required = limit_price * quantity * multiplier + cost_buffer
            resource_amounts["CASH"] = cash_required
            if quantity_unit == "OPTION_CONTRACTS":
                resource_amounts["OPTION_BUYING_POWER"] = cash_required
        elif side == "SELL":
            resource_amounts[f"SELLABLE_INVENTORY:{instrument}"] = Decimal(quantity)
            if cost_buffer:
                resource_amounts["CASH"] = cost_buffer
        if cost_buffer:
            resource_amounts["PAPER_COST_BUFFER"] = cost_buffer
        # Optional, frozen per-unit inputs allow callers to reserve margin, risk capital,
        # options buying power, or settlement cash without inventing those values here.
        configured = config.constraints.get("reservation_resource_amounts", {})
        if configured:
            if not isinstance(configured, dict) or not isinstance(configured.get(instrument, {}), dict):
                raise ForwardSessionRunnerError("reservation_resource_amounts must map instruments to resources")
            try:
                for resource, per_unit in configured.get(instrument, {}).items():
                    if str(resource) in resource_amounts:
                        raise ValueError(f"configured resource cannot override computed {resource}")
                    amount = Decimal(str(per_unit)) * quantity
                    if not amount.is_finite() or amount <= 0:
                        raise ValueError("resource amounts must be finite and positive")
                    resource_amounts[str(resource)] = amount
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ForwardSessionRunnerError(f"invalid per-unit reservation amount: {exc}") from exc
        if side == "BUY" and quantity_unit == "FUTURES_CONTRACTS" and any(
                resource_amounts.get(resource, Decimal(0)) <= 0
                for resource in ("MARGIN", "RISK_CAPITAL")):
            raise ForwardSessionRunnerError(
                "futures paper intent requires frozen per-unit MARGIN and RISK_CAPITAL amounts")
        if not resource_amounts:
            raise ForwardSessionRunnerError("paper intent has no reservable account resources")
        request = ReservationRequest(
            reservation_id=f"{session_id}::{order_id}", account_id=config.ledger_id,
            desk_id=desk_id, created_at=created_at, amounts=resource_amounts,
            source_sha256=source_sha256,
        )
        try:
            ledger.reserve(policy, request)
        except ReservationError as exc:
            raise ForwardSessionRunnerError(f"paper intent reservation denied: {exc}") from exc

    def _paper_cost_buffer(self, *, session_id: str, request: dict[str, Any],
                           config: ForwardRunConfig, quantity: int, quantity_unit: str,
                           limit_price: Decimal,
                           opposing_levels: list[tuple[Decimal, int]]) -> Decimal:
        """Reserve a paise-rounded upper bound for configured fees before paper execution."""
        if config.constraints.get("cost_schedule") is None:
            return Decimal(0)
        from financial_brain.costs.india import Side

        bucket = config.constraints.get("liquidity_bucket")
        if bucket not in {"mega", "large", "mid", "small", "micro"}:
            raise ForwardSessionRunnerError("costed paper reservation requires a valid liquidity bucket")
        multiplier = Decimal("1")
        if quantity_unit in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}:
            position_rules = config.constraints.get("position_accounting", {})
            metadata = position_rules.get(str(request.get("instrument_id", ""))) \
                if isinstance(position_rules, dict) else None
            if not isinstance(metadata, dict) or "multiplier" not in metadata:
                raise ForwardSessionRunnerError("costed derivative reservation requires explicit multiplier")
            multiplier = Decimal(str(metadata["multiplier"]))
            if not multiplier.is_finite() or multiplier <= 0:
                raise ForwardSessionRunnerError("costed derivative multiplier must be finite and positive")
        price_bound = limit_price
        if request.get("side") == "SELL" and request.get("execution_style") != "PASSIVE_LIMIT":
            executable = [price for price, depth in opposing_levels if depth > 0 and price >= limit_price]
            if executable:
                price_bound = max(executable)
        schedule = self._resolved_cost_schedule(session_id)
        lines = schedule.one_way(
            day=config.exchange_date, turnover=float(price_bound * quantity * multiplier),
            side=Side.BUY if request.get("side") == "BUY" else Side.SELL,
            bucket=str(bucket), include_impact=False,
        )
        buffer = Decimal(str(lines["total"]))
        if request.get("execution_style") == "PASSIVE_LIMIT":
            buffer += Decimal(self._passive_adverse_cost(session_id, request, limit_price, quantity))
        if not buffer.is_finite() or buffer < 0:
            raise ForwardSessionRunnerError("computed paper cost reservation is invalid")
        return buffer.quantize(Decimal("0.01"), rounding=ROUND_CEILING)

    def _release_nonfilled_paper_reservation(self, *, config: ForwardRunConfig, session_id: str,
                                             order_id: str, receipt: dict[str, Any],
                                             receipt_sha256: str) -> None:
        """Free rejected/expired paper intents; retain filled exposure pending book transfer."""
        if receipt.get("status") not in {"MISSED", "REJECTED"}:
            return
        setup = self._reservation_setup(config)
        ledger, _policy = setup
        terminal_kind = "REJECTED" if receipt["status"] == "REJECTED" else "EXPIRED"
        try:
            ledger.release(
                account_id=config.ledger_id, reservation_id=f"{session_id}::{order_id}",
                terminal_event_id=f"{session_id}:{order_id}:{receipt_sha256}",
                terminal_kind=terminal_kind,
                occurred_at=datetime.fromisoformat(str(receipt["simulated_at"])),
                source_sha256=receipt_sha256,
            )
        except ReservationError as exc:
            raise ForwardSessionRunnerError(f"paper reservation terminal reconciliation failed: {exc}") from exc

    def _attach_cost_evidence(self, session_id: str, request: dict[str, Any], receipt: dict[str, Any], *,
                              price: Decimal | None, filled_quantity: int) -> None:
        """Attach explicitly configured, dated cost line items to a simulated fill.

        Cost assumptions are opt-in run constraints. An absent schedule or liquidity bucket
        leaves the session gross-only; it never silently substitutes a default estimate.
        """
        from financial_brain.costs.india import Side

        config = self.state_store.config(session_id)
        bucket = config.constraints.get("liquidity_bucket")
        passive = request.get("execution_style") == "PASSIVE_LIMIT"
        fidelity = self._cost_fidelity_evidence(session_id, request, receipt, config, bucket)
        receipt["cost_fidelity"] = fidelity
        if config.constraints.get("cost_schedule") is None:
            receipt["simulated_adverse_selection_cost_inr"] = self._passive_adverse_cost(
                session_id, request, price, filled_quantity) if passive else "0.00"
            receipt["execution_cost_basis"] = ("PASSIVE_TRADE_THROUGH_WITH_SEPARATE_ADVERSE_SELECTION"
                                                if passive else
                                                "OBSERVED_DEPTH_WITH_SLIPPAGE_EMBEDDED_IN_FILL_PRICE")
            return
        if price is None or bucket not in {"mega", "large", "mid", "small", "micro"}:
            raise ForwardSessionRunnerError("costed fills require a valid price and declared liquidity bucket")
        try:
            schedule = self._resolved_cost_schedule(session_id)
            side = Side.BUY if request["side"] == "BUY" else Side.SELL
            multiplier = Decimal("1")
            if request.get("quantity_unit") in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}:
                position_rules = config.constraints.get("position_accounting", {})
                metadata = position_rules.get(str(request.get("instrument_id", ""))) \
                    if isinstance(position_rules, dict) else None
                if not isinstance(metadata, dict) or "multiplier" not in metadata:
                    raise ForwardSessionRunnerError(
                        "costed derivative fill requires explicit contract multiplier")
                multiplier = Decimal(str(metadata["multiplier"]))
                if not multiplier.is_finite() or multiplier <= 0:
                    raise ForwardSessionRunnerError("costed derivative multiplier must be finite and positive")
            turnover = float(price * filled_quantity * multiplier)
            # This runner has an observed opposing book and applies price impact through
            # depth walking and tick-rounded adverse execution prices. Do not add a second
            # generic bucket impact estimate to those same fills.
            lines = schedule.one_way(day=config.exchange_date, turnover=turnover, side=side, bucket=bucket,
                                     include_impact=False)
        except (KeyError, TypeError, ValueError) as exc:
            raise ForwardSessionRunnerError(f"invalid configured cost schedule: {exc}") from exc
        schedule_charge = Decimal(str(lines["total"]))
        adverse_charge = Decimal("0.00")
        if passive:
            adverse_charge = Decimal(self._passive_adverse_cost(
                session_id, request, price, filled_quantity))
        receipt["execution_cost_basis"] = ("PASSIVE_TRADE_THROUGH_WITH_SEPARATE_ADVERSE_SELECTION"
                                           if passive else
                                           "OBSERVED_DEPTH_WITH_SLIPPAGE_EMBEDDED_IN_FILL_PRICE")
        receipt["simulated_adverse_selection_cost_inr"] = format(adverse_charge, "f")
        cost_items = [{"order_id": request["order_id"], **lines}]
        if adverse_charge:
            cost_items.append({"order_id": request["order_id"], "type": "SIMULATED_ADVERSE_SELECTION",
                               "total": format(adverse_charge, "f")})
        total_charges = schedule_charge + adverse_charge
        receipt["cost_items"] = cost_items
        receipt["simulated_adverse_selection_cost_inr"] = format(adverse_charge, "f")
        receipt["charges_inr"] = format(total_charges, "f")
        fidelity["cost_model_version"] = schedule.version
        fidelity["cost_model_id"] = schedule.schedule_id
        fidelity["cost_schedule_sha256"] = schedule.source_sha256
        fidelity["cost_schedule_source"] = schedule.source_ref
        fidelity["stress_scenario"] = config.constraints.get("cost_stress_scenario", "UNAVAILABLE")
        fidelity["unavailable_fields"] = [name for name, value in fidelity.items()
                                           if value == "UNAVAILABLE"]

    def _cost_fidelity_evidence(self, session_id: str, request: dict[str, Any], receipt: dict[str, Any],
                                config: Any, bucket: Any) -> dict[str, Any]:
        provenance = receipt.get("quote_provenance") or {}
        event_ids = request.get("quote_event_ids") or request.get("input_quote_event_ids") or []
        if not event_ids:
            event_ids = request.get("market_event_ids", [])
        quote_rows = []
        for event_id in event_ids:
            row = self._con.execute("SELECT event_json, event_sha256 FROM runner_events "
                                    "WHERE session_id=? AND event_id=? AND kind='quote'",
                                    [session_id, event_id]).fetchone()
            if row is not None:
                event = json.loads(row[0])
                quote_rows.append({"event_id": event_id, "sha256": row[1],
                                   "source": event.get("source", "UNAVAILABLE"),
                                   "event_time": event.get("event_time", "UNAVAILABLE"),
                                   "received_at": event.get("received_at", "UNAVAILABLE"),
                                   "available_at": event.get("available_at", "UNAVAILABLE")})
        if not quote_rows and isinstance(provenance, dict) and provenance.get("event_id"):
            quote_rows.append({"event_id": provenance["event_id"],
                               "sha256": provenance.get("event_sha256", "UNAVAILABLE"),
                               "source": provenance.get("source", "UNAVAILABLE"),
                               "event_time": provenance.get("event_time_utc", "UNAVAILABLE"),
                               "received_at": provenance.get("received_at_utc", "UNAVAILABLE"),
                               "available_at": provenance.get("available_at_utc", "UNAVAILABLE")})
        if not quote_rows:
            instrument_id = request.get("instrument_id") or request.get("symbol")
            receipt_clock = receipt.get("simulated_at")
            if instrument_id and receipt_clock:
                candidates = self._con.execute("""SELECT event_id, event_json, event_sha256 FROM runner_events
                    WHERE session_id=? AND kind='quote' AND available_at<=?
                    ORDER BY available_at DESC, event_id DESC""", [session_id, receipt_clock]).fetchall()
                for event_id, event_raw, digest in candidates:
                    event = json.loads(event_raw)
                    event_instrument = event.get("instrument_id")
                    normalized_matches = (isinstance(event_instrument, str)
                                          and isinstance(instrument_id, str)
                                          and event_instrument.split(":", 1)[-1] ==
                                          instrument_id.split(":", 1)[-1])
                    if event_instrument != instrument_id and not normalized_matches:
                        continue
                    quote_rows.append({"event_id": event_id, "sha256": digest,
                                       "source": event.get("source", "UNAVAILABLE"),
                                       "event_time": event.get("event_time", "UNAVAILABLE"),
                                       "received_at": event.get("received_at", "UNAVAILABLE"),
                                       "available_at": event.get("available_at", "UNAVAILABLE")})
                    break
        receipt_clock = receipt.get("simulated_at", "UNAVAILABLE")
        return {"schema": "fb.cost_fidelity.v1",
                "provider_clock": quote_rows[-1]["event_time"] if quote_rows else "UNAVAILABLE",
                "receipt_clock": receipt_clock,
                "quote_source": quote_rows[-1]["source"] if quote_rows else "UNAVAILABLE",
                "quote_event_ids": [row["event_id"] for row in quote_rows],
                "quote_sha256": [row["sha256"] for row in quote_rows],
                "quote_clocks": quote_rows,
                "liquidity_bucket": bucket or "UNAVAILABLE",
                "cost_model_version": "UNAVAILABLE", "cost_model_id": "UNAVAILABLE",
                "cost_schedule_sha256": "UNAVAILABLE", "cost_schedule_source": "UNAVAILABLE",
                "stress_scenario": config.constraints.get("cost_stress_scenario", "UNAVAILABLE"),
                "impact_calibration": "UNAVAILABLE",
                "data_rights_attestation": "UNAVAILABLE",
                "unavailable_fields": ["provider_clock", "quote_source", "quote_event_ids", "quote_sha256",
                                       "liquidity_bucket", "cost_model_version", "cost_model_id",
                                       "cost_schedule_sha256", "cost_schedule_source", "stress_scenario",
                                       "impact_calibration", "data_rights_attestation"]}

    def _passive_adverse_cost(self, session_id: str, request: dict[str, Any],
                              price: Decimal | None, filled_quantity: int) -> str:
        if price is None or request.get("execution_style") != "PASSIVE_LIMIT":
            return "0.00"
        event_ids = request.get("passive_trade_event_ids", [])
        if not event_ids:
            return "0.00"
        rows = self._con.execute(
            "SELECT event_json FROM runner_events WHERE session_id=? AND event_id IN ("
            + ",".join("?" for _ in event_ids) + ") ORDER BY available_at, event_id",
            [session_id, *event_ids]).fetchall()
        limit = Decimal(str(request["limit_price"]))
        prices = [Decimal(str(event["payload"]["price"])) for row in rows
                  if (event := json.loads(row[0]))["kind"] == "tick"]
        through = [value for value in prices if
                   (value < limit if request["side"] == "BUY" else value > limit)]
        if not through:
            through_cost = Decimal(0)
        else:
            move = (limit - min(through)) if request["side"] == "BUY" else (max(through) - limit)
            through_cost = move * filled_quantity
        modeled_cost = price * filled_quantity * Decimal(str(request["adverse_slippage_bps"])) \
            / Decimal(10_000)
        cost = max(through_cost, modeled_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        return format(cost, "f")

    def _resolved_cost_schedule(self, session_id: str):
        from datetime import date

        from financial_brain.costs.india import CostModel, Segment
        from financial_brain.forward_edge.cost_schedule import CostSchedule, CostScheduleBook

        config = self.state_store.config(session_id)
        data = config.constraints.get("cost_schedule")
        if not isinstance(data, dict):
            raise ForwardSessionRunnerError("run does not contain a valid versioned cost schedule")
        try:
            schedule = CostSchedule(
                schedule_id=str(data["schedule_id"]), version=str(data["version"]),
                effective_from=date.fromisoformat(str(data["effective_from"])),
                effective_to=date.fromisoformat(str(data["effective_to"])) if data.get("effective_to") else None,
                segment=Segment(str(data["segment"])), model=CostModel(**data["model"]),
                source_ref=str(data["source_ref"]), source_sha256=str(data["source_sha256"]),
            )
            return CostScheduleBook((schedule,)).resolve(
                schedule_id=schedule.schedule_id, segment=schedule.segment, day=config.exchange_date)
        except (KeyError, TypeError, ValueError) as exc:
            raise ForwardSessionRunnerError(f"invalid configured cost schedule: {exc}") from exc

    def _persist_paper_receipt(self, session_id: str, order_id: str,
                               body: dict[str, Any], *, commit: bool = True) -> None:
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        previous = self._con.execute("SELECT receipt_sha256 FROM paper_execution_receipts "
                                     "WHERE session_id=? AND order_id=?", [session_id, order_id]).fetchone()
        if previous and previous[0] != digest:
            raise ForwardSessionRunnerError("paper execution receipt conflicts with existing result")
        if not previous:
            self._con.execute("INSERT INTO paper_execution_receipts VALUES (?, ?, ?, ?)",
                              [session_id, order_id, digest, canonical])
            self._append_audit("execution_receipt", session_id, order_id,
                               datetime.fromisoformat(body["simulated_at"]),
                               {**body, "provenance": self.provenance})
            if commit:
                self._con.commit()

    def _paper_retry_reconciled_without_effect(self, session_id: str, order_id: str) -> bool:
        """Permit retry only after durable evidence says this exact UNKNOWN simulation did not occur."""
        key = f"paper:{session_id}:{order_id}"
        try:
            state = self._con.execute("SELECT state, reconciled_by FROM outbox WHERE key=?", [key]).fetchone()
            reconciliation = self._con.execute(
                "SELECT took_effect, reconciled_by FROM reconciliations WHERE key=? "
                "ORDER BY reconciliation_id DESC LIMIT 1", [key]).fetchone()
        except sqlite3.Error:
            return False
        return bool(
            state and state[0] == "PENDING" and state[1]
            and reconciliation and reconciliation[0] == 0
            and reconciliation[1] == state[1]
        )

    def reconcile_unknown_paper_intent(self, *, session_id: str, order_id: str,
                                       reconciled_by: str) -> bool:
        """Reconcile a crash-ambiguous local simulation against its durable receipt row."""
        if not reconciled_by.strip():
            raise ForwardSessionRunnerError("paper simulation reconciliation needs an actor")
        outbox = self._outbox_kernel()
        key = f"paper:{session_id}:{order_id}"
        try:
            if key not in outbox.unknown_keys:
                raise ForwardSessionRunnerError("paper intent has no UNKNOWN outbox state")
            receipt = self._con.execute("SELECT receipt_sha256, receipt_json FROM paper_execution_receipts "
                                        "WHERE session_id=? AND order_id=?", [session_id, order_id]).fetchone()
            outbox.resolve_unknown(key, took_effect=receipt is not None, reconciled_by=reconciled_by)
            if receipt is not None:
                body = json.loads(receipt[1])
                self._append_paper_receipt_outcome(
                    session_id=session_id, order_id=order_id, receipt=body, receipt_sha256=receipt[0],
                    occurred_at=capture_local_time(self.clock, label="paper order reconciliation"),
                    reconciled_by=reconciled_by)
            else:
                intent = self._con.execute("SELECT request_json FROM paper_intents "
                                            "WHERE session_id=? AND order_id=?",
                                            [session_id, order_id]).fetchone()
                if intent is None:
                    raise ForwardSessionRunnerError("unknown paper order has no durable intent")
                request = json.loads(intent[0])
                evidence = hashlib.sha256(
                    f"paper-no-effect|{key}|{reconciled_by}".encode("utf-8")).hexdigest()
                self._append_paper_order_event(
                    session_id=session_id, order_id=order_id, state="SUBMITTED",
                    occurred_at=capture_local_time(self.clock, label="paper order reconciliation"),
                    quantity=int(request["quantity"]), filled_quantity=0,
                    reconciliation_evidence_id=evidence,
                    accounting={"source": "MANUAL_NO_EFFECT_RECONCILIATION",
                                "reconciled_by": reconciled_by})
                self._con.commit()
            return receipt is not None
        finally:
            outbox.close()

    def close_session(self, session_id: str, *, complete: bool, now: datetime | None = None,
                      reason: str | None = None) -> dict[str, Any]:
        """Close evidence with a deterministic digest; incomplete sessions remain incomplete."""
        now = now or capture_local_time(self.clock, label="session close")
        state = self.state_store.state(session_id)
        if state in {SessionState.CLOSED, SessionState.INCOMPLETE}:
            existing = self._con.execute("SELECT report_json FROM runner_session_reports WHERE session_id=?",
                                         [session_id]).fetchone()
            if existing:
                return json.loads(existing[0])
            raise ForwardSessionRunnerError("terminal session has no persisted close report")
        if state not in {SessionState.OPEN, SessionState.DRAINING}:
            raise ForwardSessionRunnerError("only an OPEN or DRAINING session can close")
        records = self.records(session_id)
        config = self.state_store.config(session_id)
        day_end = self._day_end_reconciliation(
            records, session_id=session_id, config=config, reconciled_at=now)
        position_dispositions = self._position_dispositions(
            config, records["accounting"]["positions"])
        mark_by_instrument = {row["instrument_id"]: row for row in day_end["position_marks"]}
        for disposition in position_dispositions:
            mark = mark_by_instrument.get(disposition["instrument_id"])
            if mark is not None:
                disposition["valuation_status"] = "OBSERVED_EXECUTABLE_QUOTE"
                disposition["mark_price_inr"] = mark["mark_price_inr"]
                disposition["mark_quote_event_id"] = mark["quote_event_id"]
        self._record_close_exposures(session_id=session_id, day_end=day_end,
                                     position_dispositions=position_dispositions, occurred_at=now)
        records = self.records(session_id)
        if records["unresolved_exposures"]:
            day_end["exceptions"] = sorted(set(day_end["exceptions"] + ["UNRESOLVED_EXPOSURES_OPEN"]))
            day_end["reconciled"] = False
            day_end.pop("reconciliation_sha256", None)
            day_end["reconciliation_sha256"] = hashlib.sha256(json.dumps(
                day_end, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        if complete:
            self._require_resolved_paper_intents(session_id)
            accounting = records["accounting"]
            unresolved_positions = [row for row in position_dispositions
                                    if row["disposition"] != "OVERNIGHT_CARRY_AUTHORIZED"]
            if unresolved_positions:
                raise ForwardSessionRunnerError(
                    "cannot close complete with positions requiring flatten or expiry action")
            config = self.state_store.config(session_id)
            configured_costs_missing = (config.constraints.get("cost_schedule") is not None and
                                        accounting["filled_order_count"] > 0 and
                                        accounting["status"] != "RECONCILED_NET")
            if accounting["status"] not in {"RECONCILED_GROSS", "RECONCILED_NET"} or \
                    not accounting["cash_reconciled"] or configured_costs_missing:
                raise ForwardSessionRunnerError("cannot close complete with OMS/accounting reconciliation errors")
            fixture_only = (config.mode != "LIVE_PAPER" and
                            config.constraints.get("allow_synthetic_fixture_events") is True)
            if not day_end["reconciled"] and not fixture_only:
                raise ForwardSessionRunnerError(
                    "cannot seal session with unresolved day-end reconciliation exceptions: " +
                    ", ".join(day_end["exceptions"]))
        if state is SessionState.OPEN:
            self.state_store.transition(session_id, SessionState.DRAINING, now=now)
        if complete:
            self.state_store.transition(session_id, SessionState.CLOSED, now=now)
            status = "CLOSED"
        else:
            self.state_store.transition(session_id, SessionState.INCOMPLETE, now=now,
                                        reason=reason or "session evidence incomplete")
            status = "INCOMPLETE"
        body = {"session_id": session_id, "status": status, "closed_at": now.astimezone(timezone.utc).isoformat(),
                "event_count": len(records["events"]), "decision_count": len(records["decisions"]),
                "intent_count": len(records["intents"]),
                "execution_receipt_count": len(records["execution_receipts"]),
                "forced_liquidation_events": self._forced_liquidation_events(session_id, records),
                "position_dispositions": position_dispositions,
                "day_end_reconciliation": day_end,
                "unresolved_exposures": records["unresolved_exposures"],
                "reason": reason, "records_sha256": hashlib.sha256(json.dumps(
                    records, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        report = body | {"report_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}
        report_json = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self._con.execute("INSERT INTO runner_session_reports VALUES (?, ?, ?, ?)",
                          [session_id, status, report["report_sha256"], report_json])
        self._append_audit("session_report", session_id, session_id, now, report)
        self._con.commit()
        return report

    def _record_close_exposures(self, *, session_id: str, day_end: dict[str, Any],
                                position_dispositions: list[dict[str, Any]],
                                occurred_at: datetime) -> None:
        """Turn close exceptions into durable adverse exposure records before any seal attempt."""
        exceptions = day_end["exceptions"]
        if "OMS_UNRESOLVED" in exceptions or "OMS_NONTERMINAL" in exceptions:
            order_ids = day_end["unresolved_order_ids"] or day_end["nonterminal_order_ids"] or ["unknown"]
            for order_id in order_ids:
                self.record_unresolved_exposure(
                    session_id=session_id, exposure_type="FILL_AMBIGUITY",
                    exposure_key=f"order:{order_id}", order_id=order_id if order_id != "unknown" else None,
                    reason="Paper order state or receipt is not terminal and reconciled.",
                    occurred_at=occurred_at)
        if "CASH_MISMATCH" in exceptions:
            self.record_unresolved_exposure(
                session_id=session_id, exposure_type="LEDGER_MISMATCH", exposure_key="cash-ledger",
                reason="OMS cash and accounting ledger cash do not reconcile.", occurred_at=occurred_at)
        for exception in exceptions:
            if exception.startswith("POSITION_MARK_MISSING:"):
                instrument = exception.split(":", 1)[1]
                self.record_unresolved_exposure(
                    session_id=session_id, exposure_type="NO_CONFIRMABLE_QUOTE",
                    exposure_key=f"mark:{instrument}", instrument_id=instrument,
                    quantity=day_end["positions"].get(instrument),
                    reason="No confirmable executable two-sided quote is available for the open inventory.",
                    occurred_at=occurred_at)
            elif exception.startswith("POSITION_MARK_STALE:"):
                instrument = exception.split(":", 1)[1]
                self.record_unresolved_exposure(
                    session_id=session_id, exposure_type="STALE_MARK",
                    exposure_key=f"stale-mark:{instrument}", instrument_id=instrument,
                    quantity=day_end["positions"].get(instrument),
                    reason="Latest executable quote exceeds the frozen maximum age for a day-end mark.",
                    occurred_at=occurred_at)
            elif exception.startswith("OPEN_RISK_MISSING_OR_AMBIGUOUS:"):
                instrument = exception.split(":", 1)[1]
                self.record_unresolved_exposure(
                    session_id=session_id, exposure_type="OPEN_RISK_UNKNOWN",
                    exposure_key=f"open-risk:{instrument}", instrument_id=instrument,
                    quantity=day_end["positions"].get(instrument),
                    reason="Open inventory lacks one unambiguous persisted stop-risk record.",
                    occurred_at=occurred_at)
        for disposition in position_dispositions:
            if disposition["disposition"] != "OVERNIGHT_CARRY_AUTHORIZED":
                instrument = disposition["instrument_id"]
                self.record_unresolved_exposure(
                    session_id=session_id, exposure_type="MISSING_EXIT",
                    exposure_key=f"exit:{instrument}:{disposition['disposition']}",
                    instrument_id=instrument, quantity=disposition["quantity"],
                    reason=f"Position requires {disposition['disposition']} before a complete close.",
                    occurred_at=occurred_at)

    @staticmethod
    def _day_end_reconciliation(records: dict[str, Any], *, session_id: str,
                                config: ForwardRunConfig, reconciled_at: datetime) -> dict[str, Any]:
        """Reconcile OMS, cash, costs, inventory marks and stop-risk before session sealing.

        Carried positions require a same-session executable quote and a position-monitor
        stop record. The report deliberately leaves valuation or risk unknown when either
        evidence source is absent; it never substitutes a close or last-trade price.
        """
        accounting = records["accounting"]
        exceptions: list[str] = []
        unresolved_orders = sorted(set(accounting["unresolved_order_ids"]))
        if unresolved_orders or accounting["errors"]:
            exceptions.append("OMS_UNRESOLVED")
        terminal = {"FILLED", "CANCELED", "REJECTED", "MISSED", "EXPIRED"}
        open_order_states = sorted(order_id for order_id, state in accounting["oms_order_states"].items()
                                   if state not in terminal)
        if open_order_states and "OMS_UNRESOLVED" not in exceptions:
            exceptions.append("OMS_NONTERMINAL")
        if not accounting["cash_reconciled"]:
            exceptions.append("CASH_MISMATCH")
        fills = accounting["filled_order_count"]
        fees_reconciled = fills == 0 or accounting["charges_assessed"]
        if not fees_reconciled:
            exceptions.append("FEES_UNASSESSED")

        positions: dict[str, int] = accounting["positions"]
        average_costs = accounting["average_cost_inr"]
        latest_quotes: dict[str, tuple[datetime, MarketEvent, dict[str, Any]]] = {}
        for raw_event in records["events"]:
            try:
                event_fields = {key: raw_event[key] for key in (
                    "event_id", "kind", "venue", "instrument_id", "event_time", "received_at",
                    "available_at", "payload", "source", "sequence", "decision_time", "evidence_id",
                    "source_at", "exchange_at", "published_at", "computed_at",
                ) if key in raw_event}
                event = MarketEvent.from_dict(event_fields)
            except (KeyError, TypeError, ValueError):
                continue
            if event.available_at > reconciled_at.astimezone(timezone.utc):
                continue
            quote = executable_quote(event)
            if quote is None:
                continue
            prior = latest_quotes.get(event.instrument_id)
            if prior is None or (event.available_at, event.event_id) > (prior[0], prior[1].event_id):
                latest_quotes[event.instrument_id] = (event.available_at, event, quote)

        stop_by_instrument: dict[str, set[Decimal]] = {}
        for audit in records["audit_log"]:
            if audit.get("kind") != "position_monitor":
                continue
            monitor = audit.get("record", {})
            try:
                instrument = str(monitor["instrument_id"])
                stop = Decimal(str(monitor["stop_price"]))
                available_at = datetime.fromisoformat(str(monitor["available_at"]))
            except (KeyError, TypeError, ValueError, InvalidOperation):
                continue
            if available_at <= reconciled_at.astimezone(timezone.utc) and stop.is_finite() and stop > 0:
                stop_by_instrument.setdefault(instrument, set()).add(stop)

        position_marks: list[dict[str, Any]] = []
        market_value = Decimal(0)
        unrealized = Decimal(0)
        open_risk = Decimal(0)
        marks_complete = True
        risk_complete = True
        max_mark_age_ms = config.constraints.get("max_quote_age_ms", DEFAULT_MAX_QUOTE_AGE_MS)
        if type(max_mark_age_ms) is not int or max_mark_age_ms < 0:
            raise ForwardSessionRunnerError("max_quote_age_ms must be a non-negative integer for day-end marks")
        for instrument, quantity in sorted(positions.items()):
            quote_row = latest_quotes.get(instrument)
            if quote_row is None:
                marks_complete = False
                risk_complete = False
                exceptions.append(f"POSITION_MARK_MISSING:{instrument}")
                continue
            _available_at, event, quote = quote_row
            age_ms = (reconciled_at.astimezone(timezone.utc) - event.available_at).total_seconds() * 1000
            if age_ms < 0:
                raise ForwardSessionRunnerError("day-end clock precedes latest quote availability")
            if age_ms > max_mark_age_ms:
                marks_complete = False
                risk_complete = False
                exceptions.append(f"POSITION_MARK_STALE:{instrument}")
                continue
            mark = quote["bid"] if quantity > 0 else quote["ask"]
            qty = Decimal(abs(quantity))
            signed_qty = Decimal(quantity)
            basis = Decimal(str(average_costs[instrument]))
            position_value = mark * signed_qty
            position_unrealized = (mark - basis) * signed_qty
            market_value += position_value
            unrealized += position_unrealized
            stops = stop_by_instrument.get(instrument, set())
            if len(stops) != 1:
                risk_complete = False
                exceptions.append(f"OPEN_RISK_MISSING_OR_AMBIGUOUS:{instrument}")
                stop_risk: Decimal | None = None
            else:
                stop = next(iter(stops))
                stop_risk = abs(mark - stop) * qty
                open_risk += stop_risk
            position_marks.append({
                "instrument_id": instrument, "quantity": quantity,
                "mark_price_inr": str(mark), "mark_side": "BID" if quantity > 0 else "ASK",
                "market_value_inr": str(position_value), "unrealized_gross_pnl_inr": str(position_unrealized),
                "quote_event_id": event.event_id, "quote_event_sha256": event.sha256(),
                "quote_source": event.source, "quote_available_at_utc": event.available_at.isoformat(),
                "quote_age_ms": int(age_ms),
                "stop_risk_inr": str(stop_risk) if stop_risk is not None else None,
            })
        if positions and marks_complete and risk_complete:
            open_risk_value: str | None = str(open_risk)
        elif positions:
            open_risk_value = None
        else:
            open_risk_value = "0"
        cash = Decimal(str(accounting["cash_inr"]))
        marked_equity = cash + market_value if marks_complete else None
        if not marks_complete:
            # Missing marks may already have a per-instrument exception; keep this aggregate explicit.
            if not any(value.startswith("POSITION_MARK_MISSING:") for value in exceptions):
                exceptions.append("MARKED_EQUITY_UNAVAILABLE")
        gross_only_fixture = (config.mode != "LIVE_PAPER" and
                              config.constraints.get("allow_synthetic_fixture_events") is True)
        body = {
            "schema": "fb.forward-day-end-reconciliation.v1",
            "session_id": session_id,
            "exchange_date": config.exchange_date.isoformat(),
            "reconciled_at_utc": reconciled_at.astimezone(timezone.utc).isoformat(),
            "oms_reconciled": not unresolved_orders and not accounting["errors"] and not open_order_states,
            "unresolved_order_ids": unresolved_orders,
            "nonterminal_order_ids": open_order_states,
            "cash_reconciled": bool(accounting["cash_reconciled"]),
            "cash_inr": accounting["cash_inr"],
            "inventory_reconciled": marks_complete,
            "positions": accounting["positions"],
            "position_marks": position_marks,
            "market_value_inr": str(market_value) if marks_complete else None,
            "realized_gross_pnl_inr": accounting["realized_gross_pnl_inr"],
            "unrealized_gross_pnl_inr": str(unrealized) if marks_complete else None,
            "marked_equity_inr": str(marked_equity) if marked_equity is not None else None,
            "fees_reconciled": fees_reconciled,
            "charges_inr": accounting["charges_inr"],
            "charges_assessed": accounting["charges_assessed"],
            "open_risk_inr": open_risk_value,
            "open_risk_basis": "DISTANCE_TO_FROZEN_POSITION_MONITOR_STOP" if risk_complete and positions else
                               "FLAT_BOOK" if not positions else None,
            "profitability_eligible": (not exceptions and accounting["net_pnl_eligible"]),
            "fixture_gross_only": gross_only_fixture,
            "exceptions": sorted(set(exceptions)),
            "reconciled": not exceptions,
        }
        digest = hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        return body | {"reconciliation_sha256": digest}

    @staticmethod
    def _position_dispositions(config: ForwardRunConfig,
                               positions: dict[str, int]) -> list[dict[str, Any]]:
        """Classify open paper inventory without inventing a flatten or expiry fill."""
        from financial_brain.forward_edge.instrument_rules import InstrumentRuleBook, InstrumentRuleError

        authorized = config.constraints.get("carry_authorized_instruments", [])
        if (not isinstance(authorized, list) or any(not isinstance(item, str) or not item.strip()
                                                     for item in authorized)
                or len(set(authorized)) != len(authorized)):
            raise ForwardSessionRunnerError("carry_authorized_instruments must be a unique string list")
        rule_data = config.constraints.get("instrument_rules")
        try:
            rule_book = InstrumentRuleBook(rule_data) if isinstance(rule_data, dict) else None
        except InstrumentRuleError as exc:
            raise ForwardSessionRunnerError(f"invalid instrument rules for session close: {exc}") from exc
        result: list[dict[str, Any]] = []
        for instrument, quantity in sorted(positions.items()):
            if type(quantity) is not int or quantity == 0:
                continue
            rule = None
            if rule_book is not None:
                try:
                    rule = rule_book.resolve(instrument, config.exchange_date)
                except InstrumentRuleError:
                    rule = None
            quantity_unit = rule.quantity_unit if rule else "UNKNOWN"
            expiry = rule.expiry if rule else None
            derivative = quantity_unit in {"OPTION_CONTRACTS", "FUTURES_CONTRACTS"}
            if rule is None:
                disposition = "INSTRUMENT_RULE_MISSING"
            elif derivative and expiry is None:
                disposition = "EXPIRY_RULE_MISSING"
            elif derivative and expiry is not None and expiry <= config.exchange_date:
                disposition = "EXPIRY_SETTLEMENT_REQUIRED"
            elif instrument in authorized:
                disposition = "OVERNIGHT_CARRY_AUTHORIZED"
            else:
                disposition = "INTRADAY_FLATTEN_REQUIRED"
            result.append({"instrument_id": instrument, "quantity": quantity,
                           "quantity_unit": quantity_unit,
                           "expiry": expiry.isoformat() if expiry else None,
                           "disposition": disposition,
                           "valuation_status": "NOT_PROVIDED",
                           "execution_or_settlement_fill_created": False})
        return result

    def _require_resolved_paper_intents(self, session_id: str) -> None:
        intents = self._con.execute("SELECT order_id FROM paper_intents WHERE session_id=?",
                                    [session_id]).fetchall()
        if intents:
            receipts = self._con.execute("SELECT order_id FROM paper_execution_receipts WHERE session_id=?",
                                         [session_id]).fetchall()
            if {row[0] for row in intents} != {row[0] for row in receipts}:
                raise ForwardSessionRunnerError("cannot close complete with missing paper execution receipts")
            rows = self._con.execute("SELECT key, state FROM outbox WHERE key LIKE ?",
                                     [f"paper:{session_id}:%"]).fetchall()
            expected = {f"paper:{session_id}:{row[0]}" for row in intents}
            actual = {key for key, state in rows if state == "DISPATCHED"}
            if expected != actual:
                raise ForwardSessionRunnerError("cannot close complete with pending or UNKNOWN paper outbox state")
        prefix = f"{session_id}::"
        unresolved = [history[-1]["state"] for order_ref in self.order_journal.order_ids()
                      if order_ref.startswith(prefix)
                      for history in (self.order_journal.replay(order_ref),)
                      if history and history[-1]["state"] in {
                          "CREATED", "SUBMITTED", "ACCEPTED", "WORKING", "PARTIAL",
                          "CANCEL_PENDING", "TIMED_OUT", "UNKNOWN"}]
        if unresolved:
            raise ForwardSessionRunnerError(
                f"cannot close complete with unresolved paper order states: {sorted(set(unresolved))}")
        oco_prefix = f"oco:{session_id}::"
        unresolved_oco = [history[-1]["state"] for order_ref in self.order_journal.order_ids()
                          if order_ref.startswith(oco_prefix)
                          for history in (self.order_journal.replay(order_ref),)
                          if history and history[-1]["state"] in {"CANCEL_PENDING", "UNKNOWN"}]
        if unresolved_oco:
            raise ForwardSessionRunnerError(
                f"cannot close complete with unresolved paper OCO groups: {sorted(set(unresolved_oco))}")

    def _append_record(self, kind: str, session_id: str, record: dict[str, Any]) -> None:
        event_id = f"{session_id}:{kind}"
        try:
            self.durable.append_lifecycle_record(
                session_id=session_id, kind=kind, event_id=event_id,
                occurred_at=datetime.fromisoformat(record["occurred_at"]), record=record)
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc

    def _append_audit(self, kind: str, session_id: str, record_id: str, occurred_at: datetime,
                      record: dict[str, Any]) -> None:
        try:
            self.durable.append_audit(session_id=session_id, kind=kind, record_id=record_id,
                                      occurred_at=occurred_at, record=record)
        except (DurableJournalError, sqlite3.Error) as exc:
            raise ForwardSessionRunnerError(str(exc)) from exc

    def _record_data_rejection(self, session_id: str, operation: str, reason: str,
                               events: list[MarketEvent], *,
                               context: dict[str, Any] | None = None) -> None:
        rejected_at = capture_local_time(self.clock, label="data rejection timestamp").astimezone(timezone.utc)
        source_ids = sorted(event.event_id for event in events)
        seed = json.dumps({"operation": operation, "reason": reason, "event_ids": source_ids},
                          sort_keys=True, separators=(",", ":"))
        rejection_id = hashlib.sha256(f"{seed}:{uuid.uuid4()}".encode("utf-8")).hexdigest()
        record = {"session_id": session_id, "rejection_id": rejection_id, "operation": operation,
                  "reason": reason, "source_event_ids": source_ids, "rejected_at": rejected_at.isoformat(),
                  "context": context or {}}
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        previous = self._con.execute("SELECT record_sha256 FROM runner_data_rejections "
                                     "WHERE session_id=? AND rejection_id=?", [session_id, rejection_id]).fetchone()
        if previous:
            return
        self._con.execute("INSERT INTO runner_data_rejections VALUES (?, ?, ?, ?)",
                          [session_id, rejection_id, digest, canonical])
        self._append_audit("data_rejection", session_id, rejection_id, rejected_at, record)
        self._con.commit()

