"""Canonical, immutable feature contracts with explicit point-in-time lineage.

This module describes and validates feature metadata. It deliberately does not
evaluate formula strings; feature implementations remain ordinary reviewed code.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
DATA_TYPES = frozenset({"BOOL", "CATEGORY", "FLOAT", "INT"})


class FeatureDefinitionError(ValueError):
    """Feature metadata is incomplete, inconsistent, or violates its time contract."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FeatureDefinitionError(f"{name} must be timezone-aware")
    return value


@dataclass(frozen=True, slots=True)
class FeatureInput:
    """One source in a feature's lineage, bound to a versioned schema."""

    name: str
    source_id: str
    schema_sha256: str
    event_time_field: str
    available_time_field: str

    def __post_init__(self) -> None:
        values = (self.name, self.source_id, self.event_time_field, self.available_time_field)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise FeatureDefinitionError("feature input names and timestamp fields are required")
        if not isinstance(self.schema_sha256, str) or not _SHA256.fullmatch(self.schema_sha256):
            raise FeatureDefinitionError("feature input schema hash must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class FeatureDefinition:
    """Stable identity and causal contract for one derived feature."""

    feature_id: str
    version: str
    formula: str
    window_bars: int
    market: str
    horizon: str
    inputs: tuple[FeatureInput, ...]
    lag_bars: int
    leakage_test_ids: tuple[str, ...]
    data_type: str
    formula_sha256: str = ""

    def __post_init__(self) -> None:
        text_fields = (self.feature_id, self.version, self.formula, self.market, self.horizon)
        if any(not isinstance(value, str) or not value.strip() for value in text_fields):
            raise FeatureDefinitionError("feature identity, formula, market and horizon are required")
        if isinstance(self.window_bars, bool) or not isinstance(self.window_bars, int) or self.window_bars < 1:
            raise FeatureDefinitionError("window_bars must be a positive integer")
        if isinstance(self.lag_bars, bool) or not isinstance(self.lag_bars, int) or self.lag_bars < 0:
            raise FeatureDefinitionError("lag_bars must be a non-negative integer")
        if not isinstance(self.data_type, str) or self.data_type not in DATA_TYPES:
            raise FeatureDefinitionError(f"data_type must be one of {sorted(DATA_TYPES)}")
        if (not isinstance(self.inputs, tuple) or not self.inputs
                or any(not isinstance(item, FeatureInput) for item in self.inputs)
                or len({item.name for item in self.inputs}) != len(self.inputs)):
            raise FeatureDefinitionError("feature inputs must be nonempty and uniquely named")
        if (not isinstance(self.leakage_test_ids, tuple) or not self.leakage_test_ids
                or any(not isinstance(item, str) or not item.strip() for item in self.leakage_test_ids)
                or len(set(self.leakage_test_ids)) != len(self.leakage_test_ids)):
            raise FeatureDefinitionError("unique leakage test references are required")
        actual = hashlib.sha256(self.formula.encode("utf-8")).hexdigest()
        if (not isinstance(self.formula_sha256, str)
                or (self.formula_sha256 and not _SHA256.fullmatch(self.formula_sha256))):
            raise FeatureDefinitionError("formula_sha256 must be lowercase SHA-256")
        if self.formula_sha256 and self.formula_sha256 != actual:
            raise FeatureDefinitionError("formula_sha256 does not match the formula")
        object.__setattr__(self, "formula_sha256", actual)

    def as_dict(self) -> dict[str, Any]:
        """Canonical JSON-compatible contract; tuple ordering is preserved where meaningful."""
        return {
            "feature_id": self.feature_id,
            "version": self.version,
            "formula": self.formula,
            "formula_sha256": self.formula_sha256,
            "window_bars": self.window_bars,
            "market": self.market,
            "horizon": self.horizon,
            "inputs": [
                {"name": item.name, "source_id": item.source_id,
                 "schema_sha256": item.schema_sha256,
                 "event_time_field": item.event_time_field,
                 "available_time_field": item.available_time_field}
                for item in self.inputs
            ],
            "lag_bars": self.lag_bars,
            "leakage_test_ids": list(self.leakage_test_ids),
            "data_type": self.data_type,
        }

    @property
    def identity_sha256(self) -> str:
        body = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
        return hashlib.sha256(body).hexdigest()

    def input_cutoff(self, decision_at: datetime, *, bar_minutes: int) -> datetime:
        """Latest event time allowed by the declared lag before a decision."""
        decision = _aware(decision_at, "decision_at")
        if isinstance(bar_minutes, bool) or not isinstance(bar_minutes, int) or bar_minutes < 1:
            raise FeatureDefinitionError("bar_minutes must be a positive integer")
        return decision - timedelta(minutes=self.lag_bars * bar_minutes)

    def validate_input_times(self, *, latest_event_at: datetime,
                             latest_available_at: datetime,
                             decision_at: datetime,
                             bar_minutes: int) -> None:
        """Refuse late, future, or too-recent inputs relative to the frozen lag contract."""
        event_time = _aware(latest_event_at, "latest_event_at")
        available_time = _aware(latest_available_at, "latest_available_at")
        decision = _aware(decision_at, "decision_at")
        cutoff = self.input_cutoff(decision, bar_minutes=bar_minutes)
        if event_time > cutoff:
            raise FeatureDefinitionError("feature input violates its declared bar lag")
        if available_time > decision:
            raise FeatureDefinitionError("feature input was unavailable at decision time")


@dataclass
class FeatureRegistry:
    """Small deterministic registry that rejects silent feature identity mutation."""

    definitions: dict[str, FeatureDefinition]

    def __init__(self) -> None:
        self.definitions = {}

    def register(self, definition: FeatureDefinition) -> str:
        existing = self.definitions.get(definition.feature_id)
        if existing is not None and existing.identity_sha256 != definition.identity_sha256:
            raise FeatureDefinitionError("feature id is already registered with a different contract")
        self.definitions[definition.feature_id] = definition
        return definition.identity_sha256


__all__ = ["DATA_TYPES", "FeatureDefinition", "FeatureDefinitionError", "FeatureInput", "FeatureRegistry"]
