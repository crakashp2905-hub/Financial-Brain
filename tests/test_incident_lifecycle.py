from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from financial_brain.forward_edge.incident_lifecycle import (
    IncidentLifecycleError,
    IncidentLifecycleLedger,
)
from financial_brain.forward_edge.forward_evidence_gate import evaluate_forward_evidence_gate


NOW = datetime(2026, 11, 28, 19, 0, tzinfo=timezone.utc)
STRATEGY = "a" * 64
EVIDENCE = "b" * 64


def _opened(ledger: IncidentLifecycleLedger, *, strategy_sha256: str = STRATEGY) -> None:
    ledger.open_incident(
        incident_id="incident-1", category="ACCOUNTING", severity="CRITICAL",
        owner_id="owner-1", strategy_sha256=strategy_sha256,
        summary="Cash and ledger balances disagree", evidence_sha256=EVIDENCE,
        occurred_at=NOW, event_id="open-1",
    )


def test_incident_requires_owner_containment_independent_fix_verification_and_close() -> None:
    con = sqlite3.connect(":memory:")
    ledger = IncidentLifecycleLedger(con)
    _opened(ledger)

    assert not ledger.strategy_enabled(STRATEGY)
    with pytest.raises(IncidentLifecycleError, match="verified repair or permanent disablement"):
        ledger.close(incident_id="incident-1", actor_id="owner-1", evidence_sha256=EVIDENCE,
                     occurred_at=NOW, event_id="premature-close")
    ledger.contain(incident_id="incident-1", action="ACCOUNT_HALTED", actor_id="oncall-1",
                   evidence_sha256=EVIDENCE, occurred_at=NOW, event_id="contain-1")
    with pytest.raises(IncidentLifecycleError, match="differ from its owner"):
        ledger.verify_fix(incident_id="incident-1", verified_by="owner-1",
                          verification_sha256=EVIDENCE, occurred_at=NOW, event_id="verify-owner")
    ledger.verify_fix(incident_id="incident-1", verified_by="verifier-1",
                      verification_sha256="c" * 64, occurred_at=NOW, event_id="verify-1")
    ledger.close(incident_id="incident-1", actor_id="owner-1", evidence_sha256="d" * 64,
                 occurred_at=NOW, event_id="close-1")

    assert ledger.strategy_enabled(STRATEGY)
    assert ledger.active() == []
    assert [row["kind"] for row in ledger.events()] == ["OPEN", "CONTAIN", "FIX_VERIFIED", "CLOSE"]
    con.close()


def test_permanently_disabled_strategy_stays_disabled_after_incident_closure() -> None:
    con = sqlite3.connect(":memory:")
    ledger = IncidentLifecycleLedger(con)
    _opened(ledger)
    ledger.contain(incident_id="incident-1", action="STRATEGY_DISABLED", actor_id="risk-owner",
                   evidence_sha256=EVIDENCE, occurred_at=NOW, event_id="disable-1")
    ledger.close(incident_id="incident-1", actor_id="risk-owner", evidence_sha256="c" * 64,
                 occurred_at=NOW, event_id="close-1")
    assert not ledger.strategy_enabled(STRATEGY)
    assert ledger.monetary_invariant_register() == [{
        "incident_id": "incident-1",
        "invariant": "Cash and ledger balances disagree",
        "resolved": False,
    }]
    con.close()


def test_global_incident_blocks_all_strategies_and_journal_tampering_fails_closed() -> None:
    con = sqlite3.connect(":memory:")
    ledger = IncidentLifecycleLedger(con)
    _opened(ledger, strategy_sha256="*")
    assert not ledger.strategy_enabled(STRATEGY)
    con.execute("UPDATE strategy_incident_events SET event_json='{}' WHERE event_id='open-1'")
    con.commit()
    with pytest.raises(IncidentLifecycleError, match="hash mismatch"):
        ledger.active()
    con.close()


def test_accounting_incidents_feed_the_release_blocking_monetary_register() -> None:
    con = sqlite3.connect(":memory:")
    ledger = IncidentLifecycleLedger(con)
    _opened(ledger)

    unresolved = ledger.monetary_invariant_register()
    assert unresolved == [{
        "incident_id": "incident-1",
        "invariant": "Cash and ledger balances disagree",
        "resolved": False,
    }]
    report = evaluate_forward_evidence_gate(
        plan=None, sessions=None, attribution=None, benchmark=None,
        unresolved_monetary_invariants=unresolved,
    )
    assert report["checks"]["monetary_invariants_resolved"] is False
    assert "unresolved monetary invariants block release" in " ".join(report["issues"])
    con.close()


def test_unknown_severity_and_unclassified_category_are_rejected() -> None:
    con = sqlite3.connect(":memory:")
    ledger = IncidentLifecycleLedger(con)
    with pytest.raises(IncidentLifecycleError, match="not classified"):
        ledger.open_incident(
            incident_id="bad", category="OTHER", severity="SEV-0", owner_id="owner",
            strategy_sha256=STRATEGY, summary="bad", evidence_sha256=EVIDENCE,
            occurred_at=NOW, event_id="bad-open",
        )
    con.close()

