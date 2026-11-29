from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.features.definition import FeatureDefinition, FeatureInput
from financial_brain.features.schema_lineage import (
    FeatureLineageIndex,
    FeatureMigrationRegistry,
    FeatureSchemaError,
    FeatureSchemaMigration,
    MigrationOperation,
)
from financial_brain.features.snapshot import (
    FeatureSnapshot,
    FeatureSourceHash,
    FeatureValue,
)


NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
SCHEMA_HASH = "a" * 64
SOURCE_OLD = "b" * 64
SOURCE_NEW = "c" * 64


def _definition(feature_id: str) -> FeatureDefinition:
    return FeatureDefinition(
        feature_id=feature_id, version="1", formula="x", window_bars=1,
        market="NSE_EQ", horizon="1m",
        inputs=(FeatureInput("bar", "KITE", SCHEMA_HASH, "bar_end", "available_at"),),
        lag_bars=0, leakage_test_ids=("test_no_future",), data_type="FLOAT",
    )


def _snapshot(snapshot_id: str, *, source_hash: str = SOURCE_OLD,
              feature_id: str = "ret", source_id: str = "kite:bar-1"):
    value = FeatureValue.from_definition(
        _definition(feature_id), value=0.1, observed_at=NOW - timedelta(minutes=1),
        available_at=NOW - timedelta(seconds=30),
        source_hashes=(FeatureSourceHash(source_id, source_hash),),
    )
    return FeatureSnapshot(snapshot_id, NOW, (value,))


def test_registry_applies_ordered_checksummed_transformations_and_emits_receipt():
    first = FeatureSchemaMigration(
        "feature-v1-v2", "feature", 1, 2,
        (MigrationOperation("RENAME", "close", target="raw_close"),),
    )
    second = FeatureSchemaMigration(
        "feature-v2-v3", "feature", 2, 3,
        (MigrationOperation("ADD_DEFAULT", "return_basis", default="RAW"),),
    )
    registry = FeatureMigrationRegistry()
    registry.register(first)
    registry.register(second)

    migrated, receipt = registry.migrate("feature", 1, 3, {"close": 101.5})

    assert migrated == {"raw_close": 101.5, "return_basis": "RAW"}
    assert receipt.from_version == 1 and receipt.to_version == 3
    assert receipt.migration_sha256s == (first.sha256, second.sha256)
    assert len(receipt.input_sha256) == len(receipt.output_sha256) == 64


def test_migration_checksum_is_bound_to_exact_transformation_and_schema_path():
    migration = FeatureSchemaMigration(
        "rename-close", "feature", 1, 2,
        (MigrationOperation("RENAME", "close", target="raw_close"),),
    )
    assert replace(migration, expected_sha256=migration.sha256).sha256 == migration.sha256
    with pytest.raises(FeatureSchemaError, match="checksum"):
        replace(migration, expected_sha256="0" * 64)

    registry = FeatureMigrationRegistry()
    with pytest.raises(FeatureSchemaError, match="no checksummed migration"):
        registry.migrate("feature", 1, 2, {"close": 100})
    registry.register(migration)
    with pytest.raises(FeatureSchemaError, match="ambiguous"):
        registry.register(migration)


@pytest.mark.parametrize("migration, payload", [
    (FeatureSchemaMigration("drop", "feature", 1, 2,
                            (MigrationOperation("DROP", "missing"),)), {"x": 1}),
    (FeatureSchemaMigration("rename", "feature", 1, 2,
                            (MigrationOperation("RENAME", "x", target="y"),)), {"x": 1, "y": 2}),
    (FeatureSchemaMigration("default", "feature", 1, 2,
                            (MigrationOperation("ADD_DEFAULT", "x", default=0),)), {"x": 1}),
])
def test_migration_fails_closed_on_non_applicable_operations(migration, payload):
    with pytest.raises(FeatureSchemaError):
        migration.apply(payload)


def test_correction_invalidates_only_snapshots_using_corrected_source_hash():
    index = FeatureLineageIndex()
    index.register(_snapshot("decision-old"))
    index.register(_snapshot("decision-other-hash", source_hash=SOURCE_NEW))
    index.register(_snapshot("decision-other-source", feature_id="other", source_id="nse:bar-2"))

    receipt = index.invalidate_correction(
        correction_id="corr-1", source_id="kite:bar-1", previous_sha256=SOURCE_OLD,
        replacement_sha256=SOURCE_NEW, recorded_at=NOW + timedelta(minutes=5),
    )

    assert receipt.invalidated_snapshot_ids == ("decision-old",)
    assert len(receipt.receipt_sha256) == 64
    assert not index.is_valid("decision-old")
    assert index.is_valid("decision-other-hash")
    assert index.is_valid("decision-other-source")


def test_duplicate_correction_is_idempotent_but_conflicting_reuse_is_rejected():
    index = FeatureLineageIndex()
    index.register(_snapshot("decision-old"))
    args = dict(correction_id="corr-1", source_id="kite:bar-1",
                previous_sha256=SOURCE_OLD, replacement_sha256=SOURCE_NEW,
                recorded_at=NOW + timedelta(minutes=5))
    first = index.invalidate_correction(**args)
    assert index.invalidate_correction(**args) == first
    with pytest.raises(FeatureSchemaError, match="reused"):
        index.invalidate_correction(**{**args, "replacement_sha256": "d" * 64})


def test_lineage_keeps_snapshots_immutable_and_requires_known_snapshot_queries():
    index = FeatureLineageIndex()
    original = _snapshot("stable")
    index.register(original)
    with pytest.raises(FeatureSchemaError, match="immutable"):
        index.register(_snapshot("stable", source_hash=SOURCE_NEW))
    with pytest.raises(KeyError):
        index.is_valid("missing")
