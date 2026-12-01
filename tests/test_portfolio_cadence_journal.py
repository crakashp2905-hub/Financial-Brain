import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.portfolio.cadence import FrozenCadencePolicy, evaluate_cadence
from financial_brain.portfolio.cadence_journal import CadenceJournal, CadenceJournalError

START = datetime(2026, 11, 25, 9, 15, tzinfo=timezone.utc)


def _policy():
    return FrozenCadencePolicy("swing-book", "v1", START,
                               (START + timedelta(days=1), START + timedelta(days=2)), "d" * 64)


def test_cadence_actions_and_cursor_commit_atomically_and_replay_idempotently(tmp_path):
    db_path = tmp_path / "cadence.sqlite"
    connection = sqlite3.connect(db_path)
    journal = CadenceJournal(connection)
    as_of = START + timedelta(days=1)
    policy = _policy()
    audit = evaluate_cadence(policy=policy, as_of=as_of)

    assert journal.append_audit(account_id="paper-main", audit=audit) == 2
    assert journal.cursor(account_id="paper-main", policy_sha256=policy.digest()) == as_of
    assert journal.append_audit(account_id="paper-main", audit=audit) == 0
    assert connection.execute("SELECT COUNT(*) FROM cadence_journal_events").fetchone()[0] == 2

    connection.close()
    resumed = sqlite3.connect(db_path)
    resumed_journal = CadenceJournal(resumed)
    assert resumed_journal.cursor(account_id="paper-main", policy_sha256=policy.digest()) == as_of


def test_cadence_journal_rejects_backwards_cursor_and_modified_audit_digest():
    connection = sqlite3.connect(":memory:")
    journal = CadenceJournal(connection)
    policy = _policy()
    later = evaluate_cadence(policy=policy, as_of=START + timedelta(days=2))
    earlier = evaluate_cadence(policy=policy, as_of=START + timedelta(days=1))
    journal.append_audit(account_id="paper-main", audit=later)
    with pytest.raises(CadenceJournalError, match="backwards"):
        journal.append_audit(account_id="paper-main", audit=earlier)
    with pytest.raises(CadenceJournalError, match="digest"):
        journal.append_audit(account_id="other", audit=replace(later, decisions_sha256="0" * 64))


def test_cadence_journal_guards_ordinary_mutation_and_detects_privileged_tampering():
    connection = sqlite3.connect(":memory:")
    journal = CadenceJournal(connection)
    policy = _policy()
    audit = evaluate_cadence(policy=policy, as_of=START + timedelta(days=1))
    journal.append_audit(account_id="paper-main", audit=audit)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("UPDATE cadence_journal_events SET payload_json='{}'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        connection.execute("DELETE FROM cadence_journal_events")

    connection.executescript("DROP TRIGGER cadence_journal_no_update;")
    connection.execute("UPDATE cadence_journal_events SET payload_json='{}' WHERE sequence=1")
    with pytest.raises(CadenceJournalError, match="corrupt"):
        journal.cursor(account_id="paper-main", policy_sha256=policy.digest())


def test_cadence_journal_requires_transaction_boundary_and_valid_account():
    connection = sqlite3.connect(":memory:")
    journal = CadenceJournal(connection)
    policy = FrozenCadencePolicy("swing-book", "v1", START,
                                 (START + timedelta(days=1),), "d" * 64)
    audit = evaluate_cadence(policy=policy, as_of=START + timedelta(days=1))
    with pytest.raises(CadenceJournalError, match="account_id"):
        journal.append_audit(account_id="  ", audit=audit)
    connection.execute("BEGIN")
    with pytest.raises(CadenceJournalError, match="active transaction"):
        journal.append_audit(account_id="paper-main", audit=audit)
    connection.rollback()
