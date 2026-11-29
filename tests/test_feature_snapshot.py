from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.features.definition import FeatureDefinition, FeatureInput
from financial_brain.features.snapshot import (
    FeatureSnapshot,
    FeatureSnapshotError,
    FeatureSourceHash,
    FeatureValue,
)


DECISION = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
SCHEMA_SHA = "a" * 64
SOURCE_A = FeatureSourceHash("kite-ohlcv", "b" * 64)
SOURCE_B = FeatureSourceHash("nse-corporate-actions", "c" * 64)


def definition(feature_id="return-1d", *, data_type="FLOAT", version="1"):
    return FeatureDefinition(
        feature_id=feature_id, version=version, formula="close / previous_close - 1",
        window_bars=1, market="NSE_EQ", horizon="1d",
        inputs=(FeatureInput("ohlcv", "KITE_HISTORICAL", SCHEMA_SHA, "bar_end", "received_at"),),
        lag_bars=1, leakage_test_ids=("test_no_future_data",), data_type=data_type)


def datum(defn=None, *, value=.02, observed=None, available=None,
          sources=(SOURCE_A,), missing_reason=None):
    observed = observed or DECISION - timedelta(minutes=1)
    available = available or observed + timedelta(seconds=1)
    return FeatureValue.from_definition(defn or definition(), value=value,
                                        observed_at=observed, available_at=available,
                                        source_hashes=sources, missing_reason=missing_reason)


def test_snapshot_binds_feature_contract_timestamps_sources_values_and_missingness():
    missing_def = definition("breadth", data_type="FLOAT", version="2")
    current = datum()
    missing = datum(missing_def, value=None, sources=(), missing_reason="NO_CONSTITUENT_COVERAGE")
    snapshot = FeatureSnapshot("snap-1", DECISION, (current, missing))
    serialized = snapshot.as_dict()
    assert serialized["schema"] == "fb.feature-snapshot.v1"
    assert snapshot.missingness_mask == {"return-1d": False, "breadth": True}
    rows = {row["feature_id"]: row for row in serialized["features"]}
    assert rows["return-1d"]["feature_version"] == "1"
    assert rows["return-1d"]["definition_sha256"] == definition().identity_sha256
    assert rows["return-1d"]["source_hashes"] == [{"source_id": "kite-ohlcv", "sha256": "b" * 64}]
    assert rows["breadth"]["missing_reason"] == "NO_CONSTITUENT_COVERAGE"
    assert len(snapshot.snapshot_sha256) == 64
    snapshot.validate_asof(DECISION)


def test_snapshot_hash_is_deterministic_across_feature_and_source_order():
    a = datum(sources=(SOURCE_A, SOURCE_B))
    b = datum(definition("volatility", version="3"), value=.15, sources=(SOURCE_B,))
    one = FeatureSnapshot("stable", DECISION, (a, b))
    two = FeatureSnapshot("stable", DECISION, (b, replace(a, source_hashes=(SOURCE_B, SOURCE_A))))
    assert one.snapshot_sha256 == two.snapshot_sha256


def test_snapshot_refuses_observation_or_availability_after_decision():
    with pytest.raises(FeatureSnapshotError, match="not fully available"):
        FeatureSnapshot("late", DECISION,
                        (datum(available=DECISION + timedelta(seconds=1)),))
    with pytest.raises(FeatureSnapshotError, match="not fully available"):
        FeatureSnapshot("future-event", DECISION,
                        (datum(observed=DECISION + timedelta(seconds=1),
                               available=DECISION + timedelta(seconds=2)),))
    with pytest.raises(FeatureSnapshotError, match="requested decision"):
        FeatureSnapshot("asof", DECISION, (datum(),)).validate_asof(DECISION - timedelta(seconds=2))


@pytest.mark.parametrize("changes, message", [
    ({"data_type": "BOOL", "value": 1}, "BOOL feature value"),
    ({"data_type": "INT", "value": True}, "INT feature value"),
    ({"data_type": "FLOAT", "value": float("nan")}, "finite numeric"),
    ({"data_type": "CATEGORY", "value": ""}, "nonempty string"),
])
def test_feature_value_enforces_declared_type(changes, message):
    dtype, value = changes["data_type"], changes["value"]
    with pytest.raises(FeatureSnapshotError, match=message):
        datum(definition(data_type=dtype), value=value)


def test_feature_value_requires_explicit_missingness_and_verified_sources():
    with pytest.raises(FeatureSnapshotError, match="explicit reason"):
        datum(value=None, sources=())
    with pytest.raises(FeatureSnapshotError, match="source hashes"):
        datum(value=.2, sources=())
    with pytest.raises(FeatureSnapshotError, match="SHA-256"):
        FeatureSourceHash("bad", "not-a-hash")
    with pytest.raises(FeatureSnapshotError, match="unique"):
        datum(sources=(SOURCE_A, SOURCE_A))


def test_snapshot_rejects_duplicate_feature_ids_and_naive_timestamps():
    one = datum()
    with pytest.raises(FeatureSnapshotError, match="unique"):
        FeatureSnapshot("duplicate", DECISION, (one, one))
    with pytest.raises(FeatureSnapshotError, match="timezone-aware"):
        FeatureSnapshot("naive", datetime(2026, 11, 29, 10), (one,))

