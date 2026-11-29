from __future__ import annotations

from datetime import datetime, timezone

import pytest

from financial_brain.features.definition import (
    FeatureDefinition,
    FeatureDefinitionError,
    FeatureInput,
    FeatureRegistry,
)


HASH = "a" * 64


def definition(**overrides: object) -> FeatureDefinition:
    fields: dict[str, object] = {
        "feature_id": "NSE_EQ.RETURN_5M",
        "version": "1.0.0",
        "formula": "close / close.shift(5) - 1",
        "window_bars": 5,
        "market": "NSE_EQ",
        "horizon": "5m",
        "inputs": (FeatureInput("close", "kite.minute.ohlcv", HASH, "event_at", "available_at"),),
        "lag_bars": 1,
        "leakage_test_ids": ("test_input_time_guard_applies_lag_and_decision_availability",),
        "data_type": "FLOAT",
    }
    fields.update(overrides)
    return FeatureDefinition(**fields)  # type: ignore[arg-type]


def test_definition_hashes_formula_and_full_canonical_contract() -> None:
    first = definition()
    second = definition()

    assert len(first.formula_sha256) == 64
    assert first.formula_sha256 != HASH
    assert first.identity_sha256 == second.identity_sha256
    assert first.as_dict()["inputs"][0]["schema_sha256"] == HASH
    assert first.as_dict()["lag_bars"] == 1
    assert first.as_dict()["leakage_test_ids"] == ["test_input_time_guard_applies_lag_and_decision_availability"]


def test_formula_hash_pin_rejects_mutated_formula() -> None:
    original = definition()
    with pytest.raises(FeatureDefinitionError, match="does not match"):
        definition(formula="close / close.shift(4) - 1", formula_sha256=original.formula_sha256)


@pytest.mark.parametrize("override", [
    {"window_bars": 0},
    {"lag_bars": -1},
    {"data_type": "MONEYISH"},
    {"inputs": ()},
    {"inputs": [FeatureInput("close", "kite.minute.ohlcv", HASH, "event_at", "available_at")]},
    {"leakage_test_ids": ()},
    {"leakage_test_ids": ["test_input_time_guard_applies_lag_and_decision_availability"]},
])
def test_incomplete_or_invalid_contract_is_rejected(override: dict[str, object]) -> None:
    with pytest.raises(FeatureDefinitionError):
        definition(**override)


def test_input_lineage_requires_a_versioned_schema_hash() -> None:
    with pytest.raises(FeatureDefinitionError, match="schema hash"):
        FeatureInput("close", "src", "bad", "event_at", "available_at")


def test_input_time_guard_applies_lag_and_decision_availability() -> None:
    spec = definition()
    decision = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)

    spec.validate_input_times(
        latest_event_at=datetime(2026, 11, 29, 9, 55, tzinfo=timezone.utc),
        latest_available_at=decision,
        decision_at=decision,
        bar_minutes=5,
    )

    with pytest.raises(FeatureDefinitionError, match="bar lag"):
        spec.validate_input_times(
            latest_event_at=datetime(2026, 11, 29, 9, 56, tzinfo=timezone.utc),
            latest_available_at=decision,
            decision_at=decision,
            bar_minutes=5,
        )
    with pytest.raises(FeatureDefinitionError, match="unavailable"):
        spec.validate_input_times(
            latest_event_at=datetime(2026, 11, 29, 9, 55, tzinfo=timezone.utc),
            latest_available_at=datetime(2026, 11, 29, 10, 1, tzinfo=timezone.utc),
            decision_at=decision,
            bar_minutes=5,
        )


def test_feature_registry_is_idempotent_but_rejects_contract_mutation() -> None:
    registry = FeatureRegistry()
    first = definition()
    digest = registry.register(first)

    assert registry.register(first) == digest
    with pytest.raises(FeatureDefinitionError, match="different contract"):
        registry.register(definition(formula="close / close.shift(4) - 1"))
