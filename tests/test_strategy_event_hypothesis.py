from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import hashlib

import pytest

from financial_brain.research.strategy_event_hypothesis import (
    EventAnchor,
    EventHypothesisError,
    PublicationEventHypothesis,
    PublishedEvent,
    event_snapshot_sha256,
    select_events_as_of,
)
from financial_brain.research.strategy_grammar import PredictedDirection


def _hypothesis():
    return PublicationEventHypothesis(
        "quarterly-surprise", "RESULTS", EventAnchor.PUBLICATION, PredictedDirection.UP, 10,
        "Price response begins when official results become public.",
        "No net after-cost drift beyond the matching index and cash controls.",
        "The effect disappears when dates are keyed to publication and next tradable bar.",
    )


def _event(event_id, logical_id, published, available, *, revision_of=None, period_end=date(2026, 9, 30),
           kind="RESULTS"):
    return PublishedEvent(event_id, logical_id, "INE000000001", kind, published, available,
                          "NSE_DISCLOSURE_TIMELINE", "a" * 64, hashlib.sha256(event_id.encode()).hexdigest(),
                          revision_of, period_end)


def test_event_cohort_uses_publication_and_availability_not_quarter_label():
    published = datetime(2026, 11, 15, 12, tzinfo=UTC)
    available = published + timedelta(seconds=2)
    event = _event("result-1", "logical-result-1", published, available,
                   period_end=date(2026, 9, 30))
    early_decision = published - timedelta(seconds=1)
    late_decision = published + timedelta(minutes=1)

    assert select_events_as_of(_hypothesis(), (event,), decision_at=early_decision) == ()
    snapshot, = select_events_as_of(_hypothesis(), (event,), decision_at=late_decision)
    assert snapshot.published_at == published
    assert snapshot.available_at == available
    assert snapshot.publication_age_seconds == 60

    different_quarter_label = replace(event, fiscal_period_end=date(2026, 6, 30))
    other_snapshot, = select_events_as_of(_hypothesis(), (different_quarter_label,), decision_at=late_decision)
    assert event_snapshot_sha256(snapshot) == event_snapshot_sha256(other_snapshot)


def test_revised_filing_is_selected_only_after_its_own_publication_and_availability():
    original_at = datetime(2026, 10, 25, 10, tzinfo=UTC)
    revision_at = datetime(2026, 11, 20, 10, tzinfo=UTC)
    original = _event("original", "result", original_at, original_at + timedelta(seconds=1))
    revision = _event("revision", "result", revision_at, revision_at + timedelta(seconds=1),
                      revision_of="original")

    before = select_events_as_of(_hypothesis(), (original, revision),
                                 decision_at=datetime(2026, 11, 1, tzinfo=UTC))
    after = select_events_as_of(_hypothesis(), (original, revision),
                                decision_at=datetime(2026, 11, 21, tzinfo=UTC))

    assert before[0].event_id == "original"
    assert before[0].visible_revision_chain == ("original",)
    assert after[0].event_id == "revision"
    assert after[0].visible_revision_chain == ("original", "revision")


def test_future_publications_and_unavailable_revisions_do_not_leak():
    original_at = datetime(2026, 11, 1, tzinfo=UTC)
    original = _event("original", "result", original_at, original_at + timedelta(seconds=1))
    revision_at = datetime(2026, 11, 2, tzinfo=UTC)
    revision = _event("revision", "result", revision_at, revision_at + timedelta(days=2),
                      revision_of="original")
    cutoff = datetime(2026, 11, 3, tzinfo=UTC)

    snapshot, = select_events_as_of(_hypothesis(), (original, revision), decision_at=cutoff)
    assert snapshot.event_id == "original"
    assert snapshot.visible_revision_chain == ("original",)
    assert snapshot.publication_age_seconds == (cutoff - original_at).total_seconds()


def test_event_hypothesis_and_revision_contract_reject_non_publication_clocks_and_bad_lineage():
    with pytest.raises(EventHypothesisError, match="publication timestamp anchor"):
        replace(_hypothesis(), anchor="FISCAL_PERIOD_END")

    published = datetime(2026, 11, 1, tzinfo=UTC)
    original = _event("original", "logical", published, published + timedelta(seconds=1))
    wrong_parent = _event("revision", "different-logical", published + timedelta(days=1),
                          published + timedelta(days=1, seconds=1), revision_of="original")
    with pytest.raises(EventHypothesisError, match="same logical event"):
        select_events_as_of(_hypothesis(), (original, wrong_parent),
                            decision_at=datetime(2026, 11, 3, tzinfo=UTC))

    with pytest.raises(EventHypothesisError, match="timezone-aware"):
        replace(original, published_at=datetime(2026, 11, 1))


def test_event_kind_is_scoped_and_revision_branches_are_rejected():
    published = datetime(2026, 11, 1, tzinfo=UTC)
    original = _event("original", "logical", published, published + timedelta(seconds=1))
    wrong_kind = _event("filing", "filing", published, published + timedelta(seconds=1), kind="FILING")
    assert len(select_events_as_of(_hypothesis(), (original, wrong_kind),
                                   decision_at=datetime(2026, 11, 3, tzinfo=UTC))) == 1

    revision_a = _event("rev-a", "logical", published + timedelta(days=1),
                         published + timedelta(days=1, seconds=1), revision_of="original")
    revision_b = _event("rev-b", "logical", published + timedelta(days=2),
                         published + timedelta(days=2, seconds=1), revision_of="original")
    with pytest.raises(EventHypothesisError, match="branches"):
        select_events_as_of(_hypothesis(), (original, revision_a, revision_b),
                            decision_at=datetime(2026, 11, 4, tzinfo=UTC))
