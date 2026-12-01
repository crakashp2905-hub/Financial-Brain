import base64
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.forward_edge.approvals import Approval
from financial_brain.forward_edge.champion_governance import (
    ChampionGovernanceError,
    ChampionGovernanceStore,
    ChampionPolicy,
    FinancialSafetySnapshot,
)
from financial_brain.forward_edge.custody import Receipt, TrustRoot, receipt_message
from financial_brain.execution.oms.broker import PaperBroker
from financial_brain.execution.oms.engine import OMS
from financial_brain.execution.oms.journal import Journal
from financial_brain.execution.oms import model as OMSModel


NOW = datetime(2026, 11, 16, 4, tzinfo=timezone.utc)
MANIFEST = "c" * 64


def _approval(kind, subject, scope, *, actor="Ramesh"):
    return Approval(kind, subject, scope, actor, "human", NOW - timedelta(minutes=1),
                    NOW + timedelta(hours=1))


def _trust():
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private.public_key().public_bytes_raw()
    root = TrustRoot("timestamp-provider", "key-1", base64.b64encode(public).decode("ascii"))
    anchored = NOW + timedelta(minutes=1)
    receipt = Receipt("timestamp-provider", "key-1", MANIFEST, anchored,
                      base64.b64encode(private.sign(receipt_message(
                          "timestamp-provider", "key-1", MANIFEST, anchored))).decode("ascii"))
    return receipt, {("timestamp-provider", "key-1"): root}


def _candidate():
    return ChampionPolicy("challenger-v2", "d" * 64, 0.02, 0.20)


def test_human_paper_champion_change_needs_scoped_approval_and_verified_receipt(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    safe = ChampionPolicy("naive-momentum", "a" * 64, 0.01, 0.10)
    initial = store.initialize(safe, now=NOW, live_release_sha256="e" * 64)
    assert initial.execution_mode == "SAFE_HOLD"
    candidate = _candidate()
    receipt, roots = _trust()
    state = store.change_paper_champion(
        transition_id="promote-1", policy=candidate, transition_type="PROMOTION",
        reason="human approved exact candidate after validation",
        strategy_approval=_approval("STRATEGY_ENROLLMENT", candidate.strategy_id,
                                    candidate.digest()),
        capital_approval=_approval("CAPITAL", candidate.strategy_id, candidate.digest()),
        evidence_manifest_sha256=MANIFEST, decision_at=NOW,
        earliest_entry_at=NOW + timedelta(minutes=5), receipt=receipt,
        trust_roots=roots, now=NOW + timedelta(minutes=10))
    assert state.policy == candidate
    assert state.execution_mode == "PAPER"
    assert state.entries_allowed
    assert not state.live_enabled
    assert state.live_release_sha256 == initial.live_release_sha256 == "e" * 64
    assert store.events()[-1]["custody_status"] == "VERIFIED"
    store.close()


def test_champion_change_fails_without_external_custody_or_exact_human_approval(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    safe = ChampionPolicy("naive-momentum", "a" * 64, 0.01, 0.10)
    store.initialize(safe, now=NOW)
    candidate = _candidate()
    with pytest.raises(ChampionGovernanceError, match="LOCAL_ONLY"):
        store.change_paper_champion(
            transition_id="no-receipt", policy=candidate, transition_type="PROMOTION",
            reason="candidate", strategy_approval=_approval("STRATEGY_ENROLLMENT",
                candidate.strategy_id, candidate.digest()), evidence_manifest_sha256=MANIFEST,
            decision_at=NOW, earliest_entry_at=NOW + timedelta(minutes=5), receipt=None,
            trust_roots={}, now=NOW + timedelta(minutes=10))
    receipt, roots = _trust()
    with pytest.raises(ChampionGovernanceError, match="CAPITAL approval"):
        store.change_paper_champion(
            transition_id="no-capital-approval", policy=candidate, transition_type="PROMOTION",
            reason="candidate", strategy_approval=_approval("STRATEGY_ENROLLMENT",
                candidate.strategy_id, candidate.digest()), evidence_manifest_sha256=MANIFEST,
            decision_at=NOW, earliest_entry_at=NOW + timedelta(minutes=5), receipt=receipt,
            trust_roots=roots, now=NOW + timedelta(minutes=10))
    store.close()


@pytest.mark.parametrize("trigger", ("DRIFT", "OUTAGE", "ACCOUNTING_MISMATCH", "MANUAL_PAUSE"))
def test_automatic_rollback_enters_safe_hold_and_blocks_new_orders(tmp_path, trigger):
    path = tmp_path / "champion.sqlite3"
    store = ChampionGovernanceStore(path)
    safe = ChampionPolicy("safe-naive", "a" * 64, 0.01, 0.10)
    store.initialize(safe, now=NOW)
    receipt, roots = _trust()
    candidate = _candidate()
    store.change_paper_champion(
        transition_id="promote", policy=candidate, transition_type="PROMOTION", reason="approved",
        strategy_approval=_approval("STRATEGY_ENROLLMENT", candidate.strategy_id, candidate.digest()),
        capital_approval=_approval("CAPITAL", candidate.strategy_id, candidate.digest()),
        evidence_manifest_sha256=MANIFEST, decision_at=NOW,
        earliest_entry_at=NOW + timedelta(minutes=5), receipt=receipt, trust_roots=roots,
        now=NOW + timedelta(minutes=10))
    state = store.automatic_rollback(transition_id="rollback-1", trigger=trigger,
                                     now=NOW + timedelta(minutes=11),
                                     active_order_count=2, unknown_order_count=1,
                                     active_paper_order_ids=("order-1",),
                                     unknown_paper_order_ids=("order-2",))
    assert state.policy == safe
    assert state.execution_mode == "SAFE_HOLD"
    assert not state.entries_allowed
    assert not state.live_enabled
    assert state.rollback_phase == "CANCEL_PENDING"
    assert state.pending_cancel_order_ids == ("order-1", "order-2")
    assert state.live_release_sha256 == "0" * 64
    assert store.events()[-1]["unknown_order_count"] == 1
    store.close()
    restarted = ChampionGovernanceStore(path)
    assert restarted.state() == state
    assert restarted.events()[-1]["trigger"] == trigger
    with pytest.raises(ChampionGovernanceError, match="orders are unresolved"):
        candidate = _candidate()
        receipt, roots = _trust()
        restarted.change_paper_champion(
            transition_id="blocked-new-paper", policy=candidate, transition_type="PROMOTION",
            reason="must wait for cancel reconciliation",
            strategy_approval=_approval("STRATEGY_ENROLLMENT", candidate.strategy_id, candidate.digest()),
            capital_approval=_approval("CAPITAL", candidate.strategy_id, candidate.digest()),
            evidence_manifest_sha256=MANIFEST, decision_at=NOW,
            earliest_entry_at=NOW + timedelta(minutes=5), receipt=receipt, trust_roots=roots,
            now=NOW + timedelta(minutes=12))
    restarted.close()


def test_staged_rollback_waits_for_every_paper_order_resolution_and_never_changes_release(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "staged-rollback.sqlite3")
    safe = ChampionPolicy("safe-naive", "a" * 64, 0.01, 0.10)
    state = store.initialize(safe, now=NOW, live_release_sha256="f" * 64)
    pending = store.automatic_rollback(
        transition_id="rollback-stage", trigger="OUTAGE", now=NOW + timedelta(minutes=1),
        active_order_count=2, unknown_order_count=1,
        active_paper_order_ids=("open-1",), unknown_paper_order_ids=("unknown-1",))
    assert pending.rollback_phase == "CANCEL_PENDING"
    bad_store = ChampionGovernanceStore(tmp_path / "bad-counts.sqlite3")
    bad_store.initialize(safe, now=NOW)
    with pytest.raises(ChampionGovernanceError, match="exactly match"):
        bad_store.automatic_rollback(transition_id="bad-counts", trigger="DRIFT",
                                     now=NOW + timedelta(minutes=2), active_order_count=2,
                                     unknown_order_count=0)
    bad_store.close()
    still_pending = store.resolve_rollback_order(
        transition_id="cancel-ack", order_id="open-1", state="CANCELED",
        evidence_sha256="a" * 64, now=NOW + timedelta(minutes=2))
    assert still_pending.rollback_phase == "CANCEL_PENDING"
    assert still_pending.pending_cancel_order_ids == ("unknown-1",)
    complete = store.resolve_rollback_order(
        transition_id="reconcile-ack", order_id="unknown-1", state="FILLED",
        evidence_sha256="b" * 64, now=NOW + timedelta(minutes=3))
    assert complete.rollback_phase == "COMPLETE"
    assert complete.pending_cancel_order_ids == ()
    assert not complete.entries_allowed and not complete.live_enabled
    assert complete.live_release_sha256 == state.live_release_sha256 == "f" * 64
    assert store.events()[-1]["evidence_manifest_sha256"] == "b" * 64
    store.close()


@pytest.mark.parametrize(("pnl", "drawdown", "expected"), [
    (-1000.0, 0.0, "DAILY_LOSS_LIMIT"),
    (0.0, 2000.0, "DRAWDOWN_LIMIT"),
])
def test_financial_hard_limit_snapshot_automatically_demotes_and_binds_evidence(
        tmp_path, pnl, drawdown, expected):
    store = ChampionGovernanceStore(tmp_path / "financial-limit.sqlite3")
    # The immutable safe policy has larger limits than the current champion. Rollback
    # must never increase automated exposure ceilings, even while restoring its model.
    safe = ChampionPolicy("safe", "a" * 64, 0.02, 0.30)
    store.initialize(safe, now=NOW)
    receipt, roots = _trust()
    candidate = ChampionPolicy("candidate", "d" * 64, 0.01, 0.10)
    store.change_paper_champion(
        transition_id="lower-risk-champion", policy=candidate, transition_type="DOWNGRADE",
        reason="reduce approved exposure", strategy_approval=_approval(
            "STRATEGY_ENROLLMENT", candidate.strategy_id, candidate.digest()),
        capital_approval=_approval("CAPITAL", candidate.strategy_id, candidate.digest()),
        evidence_manifest_sha256=MANIFEST, decision_at=NOW,
        earliest_entry_at=NOW + timedelta(minutes=5), receipt=receipt, trust_roots=roots,
        now=NOW + timedelta(minutes=10))
    snapshot = FinancialSafetySnapshot("f" * 64, pnl, 1000.0, drawdown, 2000.0)
    assert snapshot.breach_trigger == expected
    state = store.automatic_rollback(
        transition_id="loss-limit-rollback", trigger=expected, now=NOW + timedelta(minutes=11),
        active_order_count=0, unknown_order_count=0, financial_snapshot=snapshot)
    assert state.execution_mode == "SAFE_HOLD"
    assert not state.entries_allowed
    assert state.policy.strategy_id == safe.strategy_id
    assert state.policy.max_risk_fraction == candidate.max_risk_fraction
    assert state.policy.capital_fraction == candidate.capital_fraction
    assert store.events()[-1]["evidence_manifest_sha256"] == "f" * 64
    store.close()


def test_financial_rollback_rejects_nonbreach_or_unbound_snapshot(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "financial-limit-reject.sqlite3")
    store.initialize(ChampionPolicy("safe", "a" * 64, 0.01, 0.10), now=NOW)
    no_breach = FinancialSafetySnapshot("f" * 64, -999.0, 1000.0, 0.0, 2000.0)
    with pytest.raises(ChampionGovernanceError, match="matching breached"):
        store.automatic_rollback(
            transition_id="no-breach", trigger="DAILY_LOSS_LIMIT", now=NOW + timedelta(minutes=1),
            active_order_count=0, unknown_order_count=0, financial_snapshot=no_breach)
    with pytest.raises(ChampionGovernanceError, match="matching breached"):
        store.automatic_rollback(
            transition_id="missing-snapshot", trigger="DRAWDOWN_LIMIT", now=NOW + timedelta(minutes=1),
            active_order_count=0, unknown_order_count=0)
    store.close()


def test_live_release_pin_cannot_be_replaced_after_initialization(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "release-pin.sqlite3")
    safe = ChampionPolicy("safe-naive", "a" * 64, 0.01, 0.10)
    store.initialize(safe, now=NOW, live_release_sha256="c" * 64)
    with pytest.raises(ChampionGovernanceError, match="immutable"):
        store.initialize(safe, now=NOW, live_release_sha256="d" * 64)
    store.close()


def test_governance_rollback_dispatches_to_paper_oms_and_reconciles_terminal_state(tmp_path):
    policy = ChampionPolicy("safe", "a" * 64, 0.01, 0.10)
    governance = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    initial = governance.initialize(policy, now=NOW, live_release_sha256="9" * 64)

    journal = Journal(tmp_path / "paper-oms.duckdb")
    broker = PaperBroker()
    order = OMSModel.Order("paper-order-1", "s", "2026-11-16", "ABC", "NSE",
                           OMSModel.BUY, 10, 100.0)
    journal.record(order, "CREATED")
    approved = OMSModel.advance(order, OMSModel.APPROVED)
    journal.record(approved, "AUTO_APPROVED")
    broker_id = broker.place(order)
    submitted = OMSModel.advance(approved, OMSModel.SUBMITTED, broker_id=broker_id)
    journal.record(submitted, "SUBMITTED")
    paper_oms = OMS(journal, broker, verdicts={}, ks_path=tmp_path / "paper-killswitch.json",
                    banned=frozenset())

    pending = governance.automatic_rollback(
        transition_id="rollback-dispatch", trigger="OUTAGE", now=NOW + timedelta(minutes=1),
        active_order_count=1, unknown_order_count=0,
        active_paper_order_ids=(order.client_id,))
    assert pending.rollback_phase == "CANCEL_PENDING"
    complete = governance.dispatch_pending_paper_cancellations(
        oms=paper_oms, transition_id_prefix="rollback-oms", now=NOW + timedelta(minutes=2))
    assert complete.rollback_phase == "COMPLETE"
    assert complete.pending_cancel_order_ids == ()
    assert not complete.entries_allowed and not complete.live_enabled
    assert complete.live_release_sha256 == initial.live_release_sha256
    assert journal.get(order.client_id).state == OMSModel.CANCELLED
    assert governance.events()[-1]["evidence_manifest_sha256"]
    journal.close()
    governance.close()


def test_transition_log_is_hash_chained_and_sqlite_immutable(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "champion.sqlite3")
    store.initialize(ChampionPolicy("safe", "a" * 64, 0.01, 0.10), now=NOW)
    event = store.events()[0]
    assert event["previous_event_sha256"] == "0" * 64
    with pytest.raises(sqlite3.IntegrityError, match="champion transitions are immutable"):
        store._con.execute("UPDATE champion_transitions SET event_json='{}' WHERE sequence=0")
    store.close()
