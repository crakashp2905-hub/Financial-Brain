"""Immutable, content-addressed snapshots of point-in-time feature values."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .definition import DATA_TYPES, FeatureDefinition


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class FeatureSnapshotError(ValueError):
    """Feature values or provenance violate the snapshot contract."""


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FeatureSnapshotError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class FeatureSourceHash:
    source_id: str
    sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id.strip():
            raise FeatureSnapshotError("source_id is required")
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise FeatureSnapshotError("source hash must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class FeatureValue:
    feature_id: str
    feature_version: str
    definition_sha256: str
    data_type: str
    value: bool | int | float | str | None
    observed_at: datetime
    available_at: datetime
    source_hashes: tuple[FeatureSourceHash, ...] = ()
    missing_reason: str | None = None

    def __post_init__(self) -> None:
        if (not isinstance(self.feature_id, str) or not self.feature_id.strip()
                or not isinstance(self.feature_version, str) or not self.feature_version.strip()):
            raise FeatureSnapshotError("feature identity and version are required")
        if not isinstance(self.definition_sha256, str) or not _SHA256.fullmatch(self.definition_sha256):
            raise FeatureSnapshotError("definition hash must be lowercase SHA-256")
        if self.data_type not in DATA_TYPES:
            raise FeatureSnapshotError(f"data_type must be one of {sorted(DATA_TYPES)}")
        observed, available = _utc(self.observed_at, "observed_at"), _utc(self.available_at, "available_at")
        object.__setattr__(self, "observed_at", observed)
        object.__setattr__(self, "available_at", available)
        if available < observed:
            raise FeatureSnapshotError("feature cannot be available before observation")
        if not isinstance(self.source_hashes, tuple) or any(
                not isinstance(item, FeatureSourceHash) for item in self.source_hashes):
            raise FeatureSnapshotError("source_hashes must be a tuple of FeatureSourceHash records")
        if len({item.source_id for item in self.source_hashes}) != len(self.source_hashes):
            raise FeatureSnapshotError("source IDs must be unique for each feature value")
        if self.value is None:
            if not isinstance(self.missing_reason, str) or not self.missing_reason.strip():
                raise FeatureSnapshotError("missing feature values require an explicit reason")
        else:
            if self.missing_reason is not None:
                raise FeatureSnapshotError("observed feature values cannot carry a missing reason")
            if not self.source_hashes:
                raise FeatureSnapshotError("observed feature values require source hashes")
            if self.data_type == "BOOL" and type(self.value) is not bool:
                raise FeatureSnapshotError("BOOL feature value must be bool")
            if self.data_type == "INT" and (type(self.value) is not int):
                raise FeatureSnapshotError("INT feature value must be int")
            if self.data_type == "FLOAT" and (isinstance(self.value, bool)
                    or not isinstance(self.value, (float, int)) or not math.isfinite(self.value)):
                raise FeatureSnapshotError("FLOAT feature value must be finite numeric")
            if self.data_type == "CATEGORY" and (not isinstance(self.value, str) or not self.value.strip()):
                raise FeatureSnapshotError("CATEGORY feature value must be a nonempty string")

    @classmethod
    def from_definition(cls, definition: FeatureDefinition, *, value: bool | int | float | str | None,
                        observed_at: datetime, available_at: datetime,
                        source_hashes: tuple[FeatureSourceHash, ...] = (),
                        missing_reason: str | None = None) -> FeatureValue:
        if not isinstance(definition, FeatureDefinition):
            raise FeatureSnapshotError("a canonical FeatureDefinition is required")
        return cls(definition.feature_id, definition.version, definition.identity_sha256,
                   definition.data_type, value, observed_at, available_at,
                   source_hashes, missing_reason)

    def as_dict(self) -> dict[str, Any]:
        return {
            "feature_id": self.feature_id, "feature_version": self.feature_version,
            "definition_sha256": self.definition_sha256, "data_type": self.data_type,
            "value": self.value, "observed_at": self.observed_at.isoformat(),
            "available_at": self.available_at.isoformat(),
            "source_hashes": [{"source_id": item.source_id, "sha256": item.sha256}
                              for item in sorted(self.source_hashes, key=lambda item: item.source_id)],
            "missing": self.value is None, "missing_reason": self.missing_reason,
        }


@dataclass(frozen=True, slots=True)
class FeatureSnapshot:
    snapshot_id: str
    decision_at: datetime
    features: tuple[FeatureValue, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot_id, str) or not self.snapshot_id.strip():
            raise FeatureSnapshotError("snapshot_id is required")
        decision = _utc(self.decision_at, "decision_at")
        object.__setattr__(self, "decision_at", decision)
        if not isinstance(self.features, tuple) or not self.features or any(
                not isinstance(item, FeatureValue) for item in self.features):
            raise FeatureSnapshotError("snapshot needs a nonempty tuple of FeatureValue records")
        if len({item.feature_id for item in self.features}) != len(self.features):
            raise FeatureSnapshotError("feature IDs must be unique in a snapshot")
        for item in self.features:
            if item.observed_at > decision or item.available_at > decision:
                raise FeatureSnapshotError("feature data was not fully available at snapshot decision time")

    @property
    def missingness_mask(self) -> dict[str, bool]:
        return {item.feature_id: item.value is None for item in self.features}

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "fb.feature-snapshot.v1", "snapshot_id": self.snapshot_id,
            "decision_at": self.decision_at.isoformat(),
            "features": [item.as_dict() for item in sorted(self.features, key=lambda item: item.feature_id)],
            "missingness_mask": {key: self.missingness_mask[key] for key in sorted(self.missingness_mask)},
        }

    @property
    def snapshot_sha256(self) -> str:
        body = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
        return hashlib.sha256(body).hexdigest()

    def validate_asof(self, decision_at: datetime) -> None:
        """Refuse use after a caller asks for an earlier decision timestamp."""
        decision = _utc(decision_at, "decision_at")
        if self.decision_at > decision or any(
                item.observed_at > decision or item.available_at > decision for item in self.features):
            raise FeatureSnapshotError("feature snapshot contains data unavailable at requested decision time")


__all__ = ["FeatureSnapshot", "FeatureSnapshotError", "FeatureSourceHash", "FeatureValue"]
