import base64
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import tempfile

import duckdb
import pytest

from financial_brain.ingest.options_quotes import SCHEMA as QUOTE_SCHEMA
from financial_brain.forward_edge.approvals import Approval, ApprovalReceiptStore, approval_signed_payload
from financial_brain.forward_edge.operational_authorization import PaperOperationalPlan, REQUIRED_EMERGENCY_ACTIONS
from financial_brain.paper.options import OptionPaperError
from financial_brain.paper.options_forward import (
    SCHEMA, audit, cohort_report, operational_context, record_intent, record_outcome,
)
from financial_brain.paper.options_runner import Intent
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


IST = timezone(timedelta(hours=5, minutes=30))
DECIDED = datetime(2026, 10, 29, 10, tzinfo=IST)


def intent():
    return Intent("option-forward-1", "direction-forward-1", "a" * 64, "b" * 64,
                  "cohort-a", "v1", 123, DECIDED,
                  DECIDED + timedelta(minutes=5), 110.0)


def ledgers():
    paper, quotes = duckdb.connect(), duckdb.connect()
    paper.execute(SCHEMA)
    quotes.execute(QUOTE_SCHEMA)
    return paper, quotes


def record_authorized(con, value, *, now=None, max_loss=10_000):
    now = now or value.decided_at + timedelta(seconds=1)
    context = operational_context(value)
    start = datetime.fromisoformat(context["session_start_utc"])
    end = datetime.fromisoformat(context["session_end_utc"])
    plan = PaperOperationalPlan(
        plan_id=f"plan-{value.signal_id}", session_id=context["session_id"],
        run_config_sha256=context["run_config_sha256"], strategy_id=context["strategy_id"],
        strategy_sha256=context["strategy_sha256"], capital_source_kind="PAPER_LEDGER",
        capital_source_id="test-option-paper-ledger", capital_source_sha256="c" * 64,
        capital_available_inr=Decimal("100000"), capital_evidence_available_at_utc=start - timedelta(hours=1),
        capital_evidence_expires_at_utc=end + timedelta(hours=1), allocated_capital_inr=Decimal("100000"),
        max_loss_per_trade_inr=Decimal(str(max_loss)), max_daily_loss_inr=Decimal("30000"),
        max_drawdown_inr=Decimal("50000"), freeze_at_utc=start - timedelta(minutes=5),
        session_start_utc=start, session_end_utc=end, emergency_runbook_id="test-option-runbook",
        emergency_runbook_sha256="d" * 64, emergency_actions=REQUIRED_EMERGENCY_ACTIONS)
    key = Ed25519PrivateKey.from_private_bytes(b"\x54" * 32)
    public = key.public_key().public_bytes_raw()
    with tempfile.TemporaryDirectory() as directory:
        store = ApprovalReceiptStore(Path(directory) / "approvals.sqlite",
                                     trusted_actor_keys={"option-owner": public})
        try:
            unsigned = Approval("PAPER_SESSION_OPERATIONS", plan.plan_id, plan.scope_sha256,
                                "option-owner", "human", plan.freeze_at_utc + timedelta(minutes=1),
                                plan.session_end_utc + timedelta(minutes=30), "TEST-OPTIONS-OPS")
            signed = replace(unsigned, signature_b64=base64.b64encode(
                key.sign(approval_signed_payload(unsigned))).decode("ascii"))
            store.append(signed, now=now)
            return record_intent(con, value, operational_plan=plan, approvals=store, now=now)
        finally:
            store.close()


def test_intent_is_append_only_and_rejects_late_registration():
    paper, _ = ledgers()
    with pytest.raises(OptionPaperError, match="before its entry window"):
        record_intent(paper, intent(), now=DECIDED + timedelta(minutes=2))
    digest = record_authorized(paper, intent(), now=DECIDED + timedelta(seconds=1))
    assert len(digest) == 64
    with pytest.raises(OptionPaperError, match="already exists"):
        record_authorized(paper, intent(), now=DECIDED + timedelta(seconds=2))
    summary = audit(paper)
    assert summary["pending"] == 1
    assert summary["evidence_class"] == "LOCAL_PAPER" and summary["independently_attested"] is False


def test_prospective_option_intent_requires_a_signed_operations_plan():
    paper, _ = ledgers()
    with pytest.raises(OptionPaperError, match="signed PAPER_SESSION_OPERATIONS"):
        record_intent(paper, intent(), now=DECIDED + timedelta(seconds=1))


def test_forward_outcome_preserves_missing_quote_and_is_immutable():
    paper, quotes = ledgers()
    i = intent()
    record_authorized(paper, i, now=DECIDED + timedelta(seconds=1))
    with pytest.raises(OptionPaperError, match="before the exit window"):
        record_outcome(paper, quotes, i, now=DECIDED + timedelta(minutes=5))
    result = record_outcome(paper, quotes, i, now=DECIDED + timedelta(minutes=7))
    assert result["status"] == "NO_ENTRY_QUOTE"
    assert result["mode"] == "local_paper" and result["evidence_class"] == "LOCAL_PAPER"
    assert result["independently_attested"] is False
    with pytest.raises(OptionPaperError, match="already recorded"):
        record_outcome(paper, quotes, i, now=DECIDED + timedelta(minutes=8))
    assert audit(paper)["outcomes"] == 1
    paper.execute("UPDATE outcomes SET result = '{}' WHERE signal_id = 'option-forward-1'")
    assert audit(paper)["invalid_outcomes"] == [("cohort-a", "v1", "option-forward-1")]


def test_forward_fill_needs_observed_fresh_quotes_after_registration():
    paper, quotes = ledgers()
    i = intent()
    record_authorized(paper, i, now=DECIDED + timedelta(seconds=1))
    for received, bid in ((DECIDED + timedelta(seconds=10), 100.0),
                          (DECIDED + timedelta(minutes=5), 115.0)):
        quotes.execute("""INSERT INTO option_quotes (received_at, source_at, instrument_token, tradingsymbol,
                       underlying, expiry, strike, option_type, lot_size, bid, ask, bid_qty, ask_qty, book_quality)
                       VALUES (?, ?, 123, 'NIFTY26NOV25000CE', 'NIFTY', ?, 25000, 'CE', 65, ?, ?, 1000, 1000,
                       'TWO_SIDED')""", [received, received - timedelta(seconds=1), date(2026, 11, 5), bid, bid + 1])
    result = record_outcome(paper, quotes, i, now=DECIDED + timedelta(minutes=7))
    assert result["status"] == "CLOSED" and result["net_pnl_inr"] > 0
    assert result["evidence_class"] == "LOCAL_PAPER" and result["independently_attested"] is False
    assert audit(paper)["external_timestamp_attested"] is False


def test_option_entry_debit_cannot_exceed_approved_per_trade_cap():
    paper, quotes = ledgers()
    i = intent()
    record_authorized(paper, i, now=DECIDED + timedelta(seconds=1), max_loss=5_000)
    for received, bid in ((DECIDED + timedelta(seconds=10), 100.0),
                          (DECIDED + timedelta(minutes=5), 115.0)):
        quotes.execute("""INSERT INTO option_quotes (received_at, source_at, instrument_token, tradingsymbol,
                       underlying, expiry, strike, option_type, lot_size, bid, ask, bid_qty, ask_qty, book_quality)
                       VALUES (?, ?, 123, 'NIFTY26NOV25000CE', 'NIFTY', ?, 25000, 'CE', 65, ?, ?, 1000, 1000,
                       'TWO_SIDED')""", [received, received - timedelta(seconds=1), date(2026, 11, 5), bid, bid + 1])
    result = record_outcome(paper, quotes, i, now=DECIDED + timedelta(minutes=7))
    assert result["status"] == "SKIPPED_CAPITAL_LIMIT"
    assert result["reason"] == "APPROVED_OPTION_DEBIT_LIMIT"
    assert result["net_pnl_inr"] is None


def test_cohort_report_reconciles_pending_and_no_fill_denominator():
    paper, quotes = ledgers()
    first = intent()
    second = Intent("option-forward-2", "direction-forward-2", "c" * 64, "d" * 64,
                    "cohort-a", "v1", 123, DECIDED,
                    DECIDED + timedelta(minutes=5), 110.0)
    record_authorized(paper, first, now=DECIDED + timedelta(seconds=1))
    record_authorized(paper, second, now=DECIDED + timedelta(seconds=2))
    record_outcome(paper, quotes, first, now=DECIDED + timedelta(minutes=7))

    report = cohort_report(paper, cohort="cohort-a", rule_version="v1")

    assert report["intents"] == 2
    assert report["closed"] == report["no_entry"] == 1
    assert report["pending"] == 1
    assert report["invalid"] == []
    assert report["evidence_class"] == "LOCAL_PAPER"
    assert report["independently_attested"] is False


def test_option_paper_reserves_session_risk_and_halts_at_daily_limit():
    paper, _ = ledgers()
    first = intent()
    second = Intent("option-forward-2", "direction-forward-2", "c" * 64, "d" * 64,
                    "cohort-a", "v1", 123, DECIDED,
                    DECIDED + timedelta(minutes=5), 110.0)
    third = Intent("option-forward-3", "direction-forward-3", "e" * 64, "f" * 64,
                   "cohort-a", "v1", 123, DECIDED,
                   DECIDED + timedelta(minutes=5), 110.0)
    record_authorized(paper, first)
    record_authorized(paper, second)
    with pytest.raises(OptionPaperError, match="daily loss limit"):
        record_authorized(paper, third)
