from datetime import datetime, timedelta, timezone
from itertools import permutations

import pytest

from financial_brain.features.event_batch import (
    FeatureEventBatch,
    FeatureEventBatchError,
    FeatureInputEvent,
)


BASE = datetime(2026, 11, 29, 9, tzinfo=timezone.utc)
HASH_A = "a" * 64
HASH_B = "b" * 64


def event(event_id, minute, price, *, available_minute=None, sequence=0,
          supersedes=None, instrument="NSE:ABC", source_hash=HASH_A):
    available_minute = minute if available_minute is None else available_minute
    return FeatureInputEvent(
        "nse:ABC:minute", event_id, instrument,
        BASE + timedelta(minutes=minute), BASE + timedelta(minutes=available_minute),
        "kite-history", source_hash, {"close": price}, sequence, supersedes,
    )


def test_out_of_order_delivery_yields_same_canonical_batch_and_hash():
    rows = (event("e2", 2, 102, sequence=2), event("e0", 0, 100), event("e1", 1, 101, sequence=1))
    hashes = {
        FeatureEventBatch.build(stream_id="nse:ABC:minute", events=ordering,
                               as_of=BASE + timedelta(minutes=5)).batch_sha256
        for ordering in permutations(rows)
    }
    assert len(hashes) == 1
    batch = FeatureEventBatch.build(
        stream_id="nse:ABC:minute", events=list(reversed(rows)),
        as_of=BASE + timedelta(minutes=5),
    )
    assert [row.event_id for row in batch.events] == ["e0", "e1", "e2"]


def test_exact_duplicate_delivery_is_idempotent_and_not_counted_as_a_new_event():
    original = event("e1", 1, 101)
    one = FeatureEventBatch.build(
        stream_id=original.stream_id, events=[original], as_of=BASE + timedelta(minutes=2))
    repeated = FeatureEventBatch.build(
        stream_id=original.stream_id, events=[original, original, original],
        as_of=BASE + timedelta(minutes=2),
    )
    assert repeated.duplicate_deliveries == 2
    assert len(repeated.events) == 1
    assert repeated.batch_sha256 == one.batch_sha256


def test_conflicting_duplicate_identity_fails_closed():
    with pytest.raises(FeatureEventBatchError, match="different content"):
        FeatureEventBatch.build(
            stream_id="nse:ABC:minute", events=[event("same", 1, 100), event("same", 1, 101)],
            as_of=BASE + timedelta(minutes=2),
        )


def test_correction_changes_only_later_asof_batches_and_preserves_old_input():
    old = event("source-v1", 1, 100)
    corrected = event("source-v2", 1, 98, available_minute=5,
                      supersedes="source-v1", source_hash=HASH_B)
    history = [corrected, old]

    before = FeatureEventBatch.build(
        stream_id=old.stream_id, events=history, as_of=BASE + timedelta(minutes=3))
    after = FeatureEventBatch.build(
        stream_id=old.stream_id, events=history, as_of=BASE + timedelta(minutes=6))

    assert [row.event_id for row in before.events] == ["source-v1"]
    assert [row.event_id for row in after.events] == ["source-v2"]
    assert after.superseded_event_ids == ("source-v1",)
    assert [row.event_id for row in after.visible_history] == ["source-v1", "source-v2"]
    assert before.batch_sha256 != after.batch_sha256


def test_correction_chains_select_only_latest_visible_version():
    original = event("v1", 1, 100)
    second = event("v2", 1, 99, available_minute=3, supersedes="v1", source_hash=HASH_B)
    third = event("v3", 1, 98, available_minute=4, supersedes="v2", source_hash="c" * 64)
    batch = FeatureEventBatch.build(
        stream_id=original.stream_id, events=[original, third, second],
        as_of=BASE + timedelta(minutes=5),
    )
    assert [row.event_id for row in batch.events] == ["v3"]
    assert batch.superseded_event_ids == ("v1", "v2")


@pytest.mark.parametrize("history, message", [
    ([event("correction", 2, 98, supersedes="missing")], "parent is absent"),
    ([event("old", 1, 100), event("new", 1, 98, available_minute=1,
                                    supersedes="old")], "strictly after"),
    ([event("old", 1, 100), event("new", 2, 98, available_minute=3,
                                    supersedes="old", instrument="NSE:XYZ")], "another instrument"),
])
def test_invalid_correction_lineage_is_rejected(history, message):
    with pytest.raises(FeatureEventBatchError, match=message):
        FeatureEventBatch.build(
            stream_id="nse:ABC:minute", events=history,
            as_of=BASE + timedelta(minutes=10),
        )


def test_two_conflicting_corrections_for_one_parent_are_rejected():
    old = event("old", 1, 100)
    correction_a = event("new-a", 1, 99, available_minute=3, supersedes="old", source_hash=HASH_B)
    correction_b = event("new-b", 1, 98, available_minute=4, supersedes="old", source_hash="c" * 64)
    with pytest.raises(FeatureEventBatchError, match="conflicting corrections"):
        FeatureEventBatch.build(
            stream_id=old.stream_id, events=[old, correction_a, correction_b],
            as_of=BASE + timedelta(minutes=5),
        )


def test_future_available_events_are_excluded_and_not_miscounted_as_duplicates():
    old = event("known", 1, 100)
    later = event("future", 2, 102, available_minute=8)
    batch = FeatureEventBatch.build(
        stream_id=old.stream_id, events=[old, later, old], as_of=BASE + timedelta(minutes=4))
    assert [row.event_id for row in batch.events] == ["known"]
    assert batch.duplicate_deliveries == 1


def test_invalid_event_payload_clocks_stream_or_hash_fail_closed():
    with pytest.raises(FeatureEventBatchError, match="finite canonical JSON"):
        event("nan", 1, float("nan"))
    with pytest.raises(FeatureEventBatchError, match="before its event timestamp"):
        event("late", 3, 100, available_minute=2)
    with pytest.raises(FeatureEventBatchError, match="another stream"):
        FeatureEventBatch.build(
            stream_id="wrong", events=[event("e", 1, 100)], as_of=BASE + timedelta(minutes=4))
    with pytest.raises(FeatureEventBatchError, match="SHA-256"):
        FeatureInputEvent("x", "id", "NSE:A", BASE, BASE, "source", "bad", {})
