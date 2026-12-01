"""Human-approved paper champion changes and automatic safe-policy rollback (FE-0129..0131)."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Protocol

from financial_brain.forward_edge.approvals import (
    Approval,
    ApprovalError,
    validate_approval,
)
from financial_brain.forward_edge.custody import (
    CustodyStatus,
    Receipt,
    TrustRoot,
    classify_custody,
)


class ChampionGovernanceError(ValueError):
    """Champion transition is unauthorized, unattested or conflicts with durable state."""


class PaperRollbackOMS(Protocol):
    """Narrow paper-only cancellation interface implemented by the durable OMS."""

    def cancel_paper_orders(self, client_ids: tuple[str, ...]) -> Mapping[str, tuple[str, str]]: ...


AUTO_ROLLBACK_TRIGGERS = frozenset({
    "DRIFT", "OUTAGE", "ACCOUNTING_MISMATCH", "MANUAL_PAUSE", "NET_VALUE_DEGRADATION",
})
FINANCIAL_ROLLBACK_TRIGGERS = frozenset({"DAILY_LOSS_LIMIT", "DRAWDOWN_LIMIT"})
CHANGE_TYPES = frozenset({"PROMOTION", "DOWNGRADE", "HUMAN_EXCEPTION"})
TERMINAL_ORDER_STATES = frozenset({
    "CANCELED", "CANCELLED", "FILLED", "REJECTED", "REJECTED_RISK", "EXPIRED", "NOT_FOUND",
})
NONTERMINAL_ORDER_STATES = frozenset({
    "UNKNOWN", "CANCEL_REQUESTED", "OPEN", "PARTIAL", "SUBMITTED",
})
ZERO_SHA256 = "0" * 64


@dataclass(frozen=True)
class ChampionPolicy:
    strategy_id: str
    model_sha256: str
    max_risk_fraction: float
    capital_fraction: float

    def __post_init__(self) -> None:
        if not self.strategy_id.strip():
            raise ChampionGovernanceError("strategy ID is required")
        for name, digest in (("model", self.model_sha256),):
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ChampionGovernanceError(f"{name} hash must be lowercase SHA-256")
        for value in (self.max_risk_fraction, self.capital_fraction):
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ChampionGovernanceError("risk and capital fractions must be in [0, 1]")

    def body(self) -> dict[str, object]:
        return {"strategy_id": self.strategy_id, "model_sha256": self.model_sha256,
                "max_risk_fraction": self.max_risk_fraction,
                "capital_fraction": self.capital_fraction}

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class ChampionState:
    policy: ChampionPolicy
    execution_mode: str
    entries_allowed: bool
    live_enabled: bool
    transition_sequence: int
    event_sha256: str
    rollback_phase: str = "SAFE_HOLD"
    pending_cancel_order_ids: tuple[str, ...] = ()
    live_release_sha256: str = ZERO_SHA256


@dataclass(frozen=True)
class FinancialSafetySnapshot:
    """A source-bound paper-account loss snapshot evaluated against frozen hard limits."""

    snapshot_sha256: str
    session_net_pnl_inr: float
    session_loss_limit_inr: float
    peak_to_valley_drawdown_inr: float
    drawdown_limit_inr: float

    def __post_init__(self) -> None:
        if (len(self.snapshot_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.snapshot_sha256)):
            raise ChampionGovernanceError("financial snapshot needs a lowercase evidence SHA-256")
        values = (self.session_net_pnl_inr, self.session_loss_limit_inr,
                  self.peak_to_valley_drawdown_inr, self.drawdown_limit_inr)
        if any(not math.isfinite(value) for value in values):
            raise ChampionGovernanceError("financial snapshot values must be finite")
        if self.session_loss_limit_inr <= 0 or self.drawdown_limit_inr <= 0:
            raise ChampionGovernanceError("financial hard limits must be positive")
        if self.peak_to_valley_drawdown_inr < 0:
            raise ChampionGovernanceError("drawdown cannot be negative")

    @property
    def breach_trigger(self) -> str | None:
        if self.session_net_pnl_inr <= -self.session_loss_limit_inr:
            return "DAILY_LOSS_LIMIT"
        if self.peak_to_valley_drawdown_inr >= self.drawdown_limit_inr:
            return "DRAWDOWN_LIMIT"
        return None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ChampionGovernanceStore:
    """Hash-chained immutable champion transition store with paper-only promotion and fail-safe rollback."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("CREATE TABLE IF NOT EXISTS champion_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self._con.execute("CREATE TABLE IF NOT EXISTS champion_transitions (sequence INTEGER PRIMARY KEY, transition_id TEXT UNIQUE NOT NULL, event_sha256 TEXT NOT NULL, event_json TEXT NOT NULL)")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS champion_transitions_no_update BEFORE UPDATE ON champion_transitions BEGIN SELECT RAISE(ABORT,'champion transitions are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS champion_transitions_no_delete BEFORE DELETE ON champion_transitions BEGIN SELECT RAISE(ABORT,'champion transitions are immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS champion_metadata_no_update BEFORE UPDATE ON champion_metadata BEGIN SELECT RAISE(ABORT,'champion metadata is immutable'); END")
        self._con.execute("CREATE TRIGGER IF NOT EXISTS champion_metadata_no_delete BEFORE DELETE ON champion_metadata BEGIN SELECT RAISE(ABORT,'champion metadata is immutable'); END")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def initialize(self, safe_policy: ChampionPolicy, *, now: datetime,
                   live_release_sha256: str = ZERO_SHA256) -> ChampionState:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ChampionGovernanceError("initialization time must be timezone aware")
        if len(live_release_sha256) != 64 or any(char not in "0123456789abcdef" for char in live_release_sha256):
            raise ChampionGovernanceError("live release pin must be lowercase SHA-256")
        metadata = self._con.execute("SELECT value FROM champion_metadata WHERE key='safe_policy'").fetchone()
        encoded_policy = _canonical(safe_policy.body())
        if metadata:
            if metadata[0] != encoded_policy:
                raise ChampionGovernanceError("safe policy is immutable after governance initialization")
            release_pin = self._con.execute(
                "SELECT value FROM champion_metadata WHERE key='live_release_sha256'").fetchone()
            if release_pin is None or release_pin[0] != live_release_sha256:
                raise ChampionGovernanceError("live-account release pin is immutable after initialization")
            return self.state()
        if self._con.execute("SELECT 1 FROM champion_transitions LIMIT 1").fetchone():
            raise ChampionGovernanceError("transition log exists without safe policy metadata")
        self._con.execute("INSERT INTO champion_metadata VALUES ('safe_policy',?)", [encoded_policy])
        self._con.execute("INSERT INTO champion_metadata VALUES ('live_release_sha256',?)",
                          [live_release_sha256])
        body = {"sequence": 0, "transition_id": "governance-initialization",
                "occurred_at": now.astimezone(timezone.utc).isoformat(),
                "transition_type": "INITIAL", "trigger": "BOOTSTRAP_SAFE_HOLD",
                "actor_id": "system", "actor_type": "system", "from_policy": None,
                "to_policy": safe_policy.body(), "execution_mode": "SAFE_HOLD",
                "entries_allowed": False, "live_enabled": False,
                "approval_sha256": None, "custody_status": None,
                "evidence_manifest_sha256": None, "active_order_count": 0,
                "unknown_order_count": 0, "rollback_phase": "SAFE_HOLD",
                "cancel_resolutions": {}, "live_release_sha256": live_release_sha256,
                "previous_event_sha256": "0" * 64}
        digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
        self._con.execute("INSERT INTO champion_transitions VALUES (?,?,?,?)",
                          [0, "governance-initialization", digest,
                           _canonical({**body, "event_sha256": digest})])
        self._con.commit()
        return self.state()

    def state(self) -> ChampionState:
        row = self._con.execute("SELECT sequence,event_sha256,event_json FROM champion_transitions ORDER BY sequence DESC LIMIT 1").fetchone()
        if row is None:
            raise ChampionGovernanceError("champion governance has not been initialized")
        event = json.loads(row[2])
        policy = ChampionPolicy(**event["to_policy"])
        resolutions = event.get("cancel_resolutions", {})
        if not isinstance(resolutions, dict):
            raise ChampionGovernanceError("rollback cancellation state is malformed")
        pending = tuple(sorted(order_id for order_id, state in resolutions.items()
                               if state not in TERMINAL_ORDER_STATES))
        return ChampionState(policy, event["execution_mode"], bool(event["entries_allowed"]),
                             bool(event["live_enabled"]), int(row[0]), str(row[1]),
                             str(event.get("rollback_phase", "SAFE_HOLD")), pending,
                             str(event.get("live_release_sha256", ZERO_SHA256)))

    def _append(self, *, transition_id: str, transition_type: str, trigger: str,
                actor_id: str, actor_type: str, new_policy: ChampionPolicy,
                execution_mode: str, entries_allowed: bool, approval_sha256: str | None,
                custody_status: str | None, evidence_manifest_sha256: str | None,
                active_order_count: int, unknown_order_count: int, now: datetime,
                rollback_phase: str | None = None,
                cancel_resolutions: Mapping[str, str] | None = None) -> ChampionState:
        current = self.state()
        if not transition_id.strip() or not trigger.strip() or not actor_id.strip():
            raise ChampionGovernanceError("transition ID, trigger and actor are required")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ChampionGovernanceError("transition time must be timezone aware")
        if type(active_order_count) is not int or active_order_count < 0:
            raise ChampionGovernanceError("active order count must be non-negative")
        if type(unknown_order_count) is not int or not 0 <= unknown_order_count <= active_order_count:
            raise ChampionGovernanceError("unknown order count must be within active order count")
        prior_sequence = current.transition_sequence
        sequence = prior_sequence + 1
        body = {"sequence": sequence, "transition_id": transition_id,
                "occurred_at": now.astimezone(timezone.utc).isoformat(),
                "transition_type": transition_type, "trigger": trigger,
                "actor_id": actor_id, "actor_type": actor_type,
                "from_policy": current.policy.body(), "to_policy": new_policy.body(),
                "execution_mode": execution_mode, "entries_allowed": entries_allowed,
                "live_enabled": False, "approval_sha256": approval_sha256,
                "custody_status": custody_status,
                "evidence_manifest_sha256": evidence_manifest_sha256,
                "active_order_count": active_order_count,
                "unknown_order_count": unknown_order_count,
                "rollback_phase": rollback_phase or current.rollback_phase,
                "cancel_resolutions": dict(cancel_resolutions or {}),
                "live_release_sha256": current.live_release_sha256,
                "previous_event_sha256": current.event_sha256}
        digest = hashlib.sha256(_canonical(body).encode()).hexdigest()
        encoded = _canonical({**body, "event_sha256": digest})
        try:
            self._con.execute("INSERT INTO champion_transitions VALUES (?,?,?,?)",
                              [sequence, transition_id, digest, encoded])
            self._con.commit()
        except sqlite3.IntegrityError as exc:
            self._con.rollback()
            raise ChampionGovernanceError("transition sequence or ID already exists") from exc
        return self.state()

    def change_paper_champion(self, *, transition_id: str, policy: ChampionPolicy,
                              transition_type: str, reason: str,
                              strategy_approval: Approval,
                              evidence_manifest_sha256: str,
                              decision_at: datetime, earliest_entry_at: datetime,
                              receipt: Receipt | None,
                              trust_roots: Mapping[tuple[str, str], TrustRoot],
                              now: datetime, capital_approval: Approval | None = None) -> ChampionState:
        """Change the paper champion only with exact human approvals and verified pre-entry custody."""
        current = self.state()
        if current.rollback_phase == "CANCEL_PENDING":
            raise ChampionGovernanceError("paper champion cannot change while rollback orders are unresolved")
        if transition_type not in CHANGE_TYPES:
            raise ChampionGovernanceError("unsupported human champion transition type")
        if not reason.strip():
            raise ChampionGovernanceError("human champion change needs a reason")
        custody = classify_custody(manifest_sha256=evidence_manifest_sha256,
                                   decision_at_utc=decision_at,
                                   entry_earliest_at_utc=earliest_entry_at,
                                   receipt=receipt, trust_roots=trust_roots)
        if custody is not CustodyStatus.VERIFIED:
            raise ChampionGovernanceError(f"independent pre-entry evidence is {custody.value}")
        try:
            validate_approval(strategy_approval, kind="STRATEGY_ENROLLMENT",
                              subject=policy.strategy_id, scope_sha256=policy.digest(), now=now)
            if ((current.policy.max_risk_fraction != policy.max_risk_fraction
                 or current.policy.capital_fraction != policy.capital_fraction)):
                if capital_approval is None:
                    raise ApprovalError("risk/capital change needs a separate human CAPITAL approval")
                validate_approval(capital_approval, kind="CAPITAL", subject=policy.strategy_id,
                                  scope_sha256=policy.digest(), now=now)
        except ApprovalError as exc:
            raise ChampionGovernanceError(f"human approval rejected: {exc}") from exc
        def approval_payload(approval: Approval | None) -> dict[str, object] | None:
            if approval is None:
                return None
            return {"kind": approval.kind, "subject": approval.subject,
                    "scope_sha256": approval.scope_sha256, "actor_id": approval.actor_id,
                    "actor_type": approval.actor_type,
                    "approved_at_utc": approval.approved_at_utc.astimezone(timezone.utc).isoformat(),
                    "expires_at_utc": approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
                    "adr_ref": approval.adr_ref}
        approval_body = {"strategy": approval_payload(strategy_approval),
                         "capital": approval_payload(capital_approval)}
        approval_hash = hashlib.sha256(_canonical(approval_body).encode()).hexdigest()
        return self._append(transition_id=transition_id, transition_type=transition_type,
                            trigger=reason, actor_id=strategy_approval.actor_id,
                            actor_type="human", new_policy=policy,
                            execution_mode="PAPER", entries_allowed=True,
                            approval_sha256=approval_hash, custody_status=custody.value,
                            evidence_manifest_sha256=evidence_manifest_sha256,
                            active_order_count=0, unknown_order_count=0, now=now,
                            rollback_phase="NONE", cancel_resolutions={})

    def automatic_rollback(self, *, transition_id: str, trigger: str, now: datetime,
                           active_order_count: int, unknown_order_count: int,
                           active_paper_order_ids: tuple[str, ...] = (),
                           unknown_paper_order_ids: tuple[str, ...] = (),
                           financial_snapshot: FinancialSafetySnapshot | None = None,
                           evidence_manifest_sha256: str | None = None) -> ChampionState:
        """Enter SAFE_HOLD and durably stage cancellation/reconciliation of paper orders.

        This writes no broker cancellation. Callers must later append a verified OMS
        resolution for every requested paper order before a new paper champion is allowed.
        """
        if trigger not in AUTO_ROLLBACK_TRIGGERS | FINANCIAL_ROLLBACK_TRIGGERS:
            raise ChampionGovernanceError("unsupported automatic rollback trigger")
        if trigger in FINANCIAL_ROLLBACK_TRIGGERS:
            if financial_snapshot is None or financial_snapshot.breach_trigger != trigger:
                raise ChampionGovernanceError("financial rollback requires a matching breached hard-limit snapshot")
            if evidence_manifest_sha256 is not None:
                raise ChampionGovernanceError("financial rollback evidence must come from its hard-limit snapshot")
        elif financial_snapshot is not None:
            raise ChampionGovernanceError("financial snapshot is only valid for a financial hard-limit trigger")
        elif trigger == "NET_VALUE_DEGRADATION" and evidence_manifest_sha256 is None:
            raise ChampionGovernanceError("net-value rollback requires a degradation decision digest")
        elif evidence_manifest_sha256 is not None and (
                len(evidence_manifest_sha256) != 64
                or any(char not in "0123456789abcdef" for char in evidence_manifest_sha256)):
            raise ChampionGovernanceError("operational rollback evidence must be lowercase SHA-256")
        ids = active_paper_order_ids + unknown_paper_order_ids
        if (len(ids) != len(set(ids)) or any(not isinstance(value, str) or not value.strip() for value in ids)
                or active_order_count != len(ids) or unknown_order_count != len(unknown_paper_order_ids)):
            raise ChampionGovernanceError("rollback order IDs must exactly match active and unknown counts")
        current = self.state()
        if current.rollback_phase == "CANCEL_PENDING":
            raise ChampionGovernanceError("an earlier rollback still has unresolved orders")
        row = self._con.execute("SELECT value FROM champion_metadata WHERE key='safe_policy'").fetchone()
        if row is None:
            raise ChampionGovernanceError("safe rollback policy is not initialized")
        safe_policy = ChampionPolicy(**json.loads(row[0]))
        # A rollback can restore a safer model, but its automated transition may never
        # raise either exposure ceiling relative to the currently approved champion.
        safe_policy = ChampionPolicy(
            safe_policy.strategy_id, safe_policy.model_sha256,
            min(safe_policy.max_risk_fraction, current.policy.max_risk_fraction),
            min(safe_policy.capital_fraction, current.policy.capital_fraction),
        )
        resolutions = {order_id: "CANCEL_REQUESTED" for order_id in active_paper_order_ids}
        resolutions.update({order_id: "UNKNOWN" for order_id in unknown_paper_order_ids})
        phase = "CANCEL_PENDING" if ids else "COMPLETE"
        return self._append(transition_id=transition_id, transition_type="AUTOMATIC_ROLLBACK",
                            trigger=trigger, actor_id="system:safety-monitor", actor_type="system",
                            new_policy=safe_policy, execution_mode="SAFE_HOLD", entries_allowed=False,
                            approval_sha256=None, custody_status=None,
                            evidence_manifest_sha256=(financial_snapshot.snapshot_sha256
                                                      if financial_snapshot else evidence_manifest_sha256),
                            active_order_count=active_order_count,
                            unknown_order_count=unknown_order_count, now=now,
                            rollback_phase=phase, cancel_resolutions=resolutions)

    def resolve_rollback_order(self, *, transition_id: str, order_id: str, state: str,
                               evidence_sha256: str, now: datetime) -> ChampionState:
        """Persist an evidence-bound OMS result; unknown or pending orders keep SAFE_HOLD latched."""
        current = self.state()
        if current.rollback_phase != "CANCEL_PENDING":
            raise ChampionGovernanceError("there is no pending rollback cancellation")
        if order_id not in current.pending_cancel_order_ids:
            raise ChampionGovernanceError("order is not pending in the current rollback")
        if state not in TERMINAL_ORDER_STATES | NONTERMINAL_ORDER_STATES:
            raise ChampionGovernanceError("unsupported rollback order resolution")
        if len(evidence_sha256) != 64 or any(char not in "0123456789abcdef" for char in evidence_sha256):
            raise ChampionGovernanceError("order resolution needs a lowercase evidence SHA-256")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ChampionGovernanceError("order resolution time must be timezone aware")
        events = self.events()
        prior_resolutions = events[-1].get("cancel_resolutions", {})
        if (not isinstance(prior_resolutions, dict)
                or any(not isinstance(key, str) or not isinstance(value, str)
                       for key, value in prior_resolutions.items())):
            raise ChampionGovernanceError("rollback cancellation journal is malformed")
        resolutions: dict[str, str] = dict(prior_resolutions)
        if resolutions.get(order_id) in TERMINAL_ORDER_STATES:
            raise ChampionGovernanceError("terminal rollback order resolution is immutable")
        resolutions[order_id] = state
        pending = [value for value in resolutions.values() if value not in TERMINAL_ORDER_STATES]
        phase = "CANCEL_PENDING" if pending else "COMPLETE"
        unknown = sum(value == "UNKNOWN" for value in pending)
        return self._append(transition_id=transition_id, transition_type="ROLLBACK_ORDER_RESOLUTION",
                            trigger=f"{order_id}:{state}:{evidence_sha256}",
                            actor_id="system:paper-oms-reconciler", actor_type="system",
                            new_policy=current.policy, execution_mode="SAFE_HOLD", entries_allowed=False,
                            approval_sha256=None, custody_status=None,
                            evidence_manifest_sha256=evidence_sha256,
                            active_order_count=len(pending), unknown_order_count=unknown, now=now,
                            rollback_phase=phase, cancel_resolutions=resolutions)

    def dispatch_pending_paper_cancellations(self, *, oms: PaperRollbackOMS,
                                             transition_id_prefix: str, now: datetime) -> ChampionState:
        """Dispatch staged IDs to the paper OMS, then bind each returned state to its journal hash.

        The OMS method itself refuses non-paper brokers. Any exception leaves this governance
        journal in SAFE_HOLD/CANCEL_PENDING so dispatch can be retried after restart.
        """
        current = self.state()
        if current.rollback_phase != "CANCEL_PENDING" or not current.pending_cancel_order_ids:
            raise ChampionGovernanceError("there are no pending paper OMS cancellations to dispatch")
        if not transition_id_prefix.strip():
            raise ChampionGovernanceError("rollback dispatch needs a transition ID prefix")
        receipts = oms.cancel_paper_orders(current.pending_cancel_order_ids)
        if not isinstance(receipts, Mapping) or set(receipts) != set(current.pending_cancel_order_ids):
            raise ChampionGovernanceError("paper OMS cancellation results do not match the staged order IDs")
        state = current
        for index, order_id in enumerate(current.pending_cancel_order_ids):
            receipt = receipts[order_id]
            if (not isinstance(receipt, tuple) or len(receipt) != 2
                    or not isinstance(receipt[0], str) or not isinstance(receipt[1], str)):
                raise ChampionGovernanceError("paper OMS cancellation result is malformed")
            order_state, journal_sha256 = receipt
            state = self.resolve_rollback_order(
                transition_id=f"{transition_id_prefix}:{index}:{order_id}",
                order_id=order_id, state=order_state, evidence_sha256=journal_sha256, now=now)
        return state

    def events(self) -> tuple[dict[str, object], ...]:
        rows = self._con.execute("SELECT sequence,event_sha256,event_json FROM champion_transitions ORDER BY sequence").fetchall()
        previous = "0" * 64
        output = []
        for expected_sequence, (sequence, digest, encoded) in enumerate(rows):
            event = json.loads(encoded)
            claimed = event.pop("event_sha256")
            calculated = hashlib.sha256(_canonical(event).encode()).hexdigest()
            if (sequence != expected_sequence or claimed != digest or calculated != digest
                    or event["previous_event_sha256"] != previous):
                raise ChampionGovernanceError("champion transition hash chain is invalid")
            event["event_sha256"] = claimed
            previous = digest
            output.append(event)
        return tuple(output)
