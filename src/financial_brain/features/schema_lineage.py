"""Checksummed feature-payload migrations and correction-driven lineage invalidation.

This module is an in-memory, deterministic contract. It does not replace the repository's
DuckDB migrations or claim durable integration with every feature materialization.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from .snapshot import FeatureSnapshot

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MigrationKind = Literal["RENAME", "DROP", "ADD_DEFAULT"]


class FeatureSchemaError(ValueError):
    """A feature migration, lineage link, or correction violates its contract."""


def _digest(payload: Any) -> str:
    try:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise FeatureSchemaError("migration values must be canonical JSON") from exc
    return hashlib.sha256(encoded).hexdigest()


def _aware(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise FeatureSchemaError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class MigrationOperation:
    kind: MigrationKind
    field: str
    target: str | None = None
    default: Any = None

    def __post_init__(self) -> None:
        if self.kind not in {"RENAME", "DROP", "ADD_DEFAULT"}:
            raise FeatureSchemaError("unsupported feature migration operation")
        if not isinstance(self.field, str) or not self.field.strip():
            raise FeatureSchemaError("migration field is required")
        if self.kind == "RENAME":
            if not isinstance(self.target, str) or not self.target.strip() or self.target == self.field:
                raise FeatureSchemaError("rename requires a distinct target field")
        elif self.target is not None:
            raise FeatureSchemaError("only rename operations may have a target")
        if self.kind != "ADD_DEFAULT" and self.default is not None:
            raise FeatureSchemaError("only ADD_DEFAULT may supply a default")
        if self.kind == "ADD_DEFAULT":
            _digest(self.default)

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "field": self.field, "target": self.target,
                "default": self.default}


@dataclass(frozen=True, slots=True)
class FeatureSchemaMigration:
    migration_id: str
    entity: str
    from_version: int
    to_version: int
    operations: tuple[MigrationOperation, ...]
    expected_sha256: str | None = None

    def __post_init__(self) -> None:
        if not self.migration_id.strip() or not self.entity.strip():
            raise FeatureSchemaError("migration identity and entity are required")
        if (type(self.from_version) is not int or type(self.to_version) is not int
                or self.from_version < 1 or self.to_version != self.from_version + 1):
            raise FeatureSchemaError("schema migrations must advance exactly one positive version")
        if not isinstance(self.operations, tuple) or not self.operations or any(
                not isinstance(op, MigrationOperation) for op in self.operations):
            raise FeatureSchemaError("migration operations must be a nonempty tuple")
        if self.expected_sha256 is not None:
            if not _SHA256.fullmatch(self.expected_sha256):
                raise FeatureSchemaError("expected migration hash must be lowercase SHA-256")
            if self.expected_sha256 != self.sha256:
                raise FeatureSchemaError("migration checksum does not match its transformation")

    @property
    def sha256(self) -> str:
        return _digest({"migration_id": self.migration_id, "entity": self.entity,
                        "from_version": self.from_version, "to_version": self.to_version,
                        "operations": [operation.as_dict() for operation in self.operations]})

    def apply(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise FeatureSchemaError("migration payload must be an object")
        _digest(payload)
        result = dict(payload)
        for operation in self.operations:
            if operation.kind == "RENAME":
                target = operation.target
                if (not isinstance(target, str) or operation.field not in result
                        or target in result):
                    raise FeatureSchemaError("rename source must exist and target must be absent")
                result[target] = result.pop(operation.field)
            elif operation.kind == "DROP":
                if operation.field not in result:
                    raise FeatureSchemaError("drop field must exist")
                del result[operation.field]
            else:
                if operation.field in result:
                    raise FeatureSchemaError("default field must be absent")
                result[operation.field] = operation.default
        _digest(result)
        return result


@dataclass(frozen=True, slots=True)
class MigrationReceipt:
    entity: str
    from_version: int
    to_version: int
    input_sha256: str
    output_sha256: str
    migration_sha256s: tuple[str, ...]


@dataclass
class FeatureMigrationRegistry:
    migrations: dict[tuple[str, int], FeatureSchemaMigration] = field(default_factory=dict)

    def register(self, migration: FeatureSchemaMigration) -> None:
        key = (migration.entity, migration.from_version)
        if key in self.migrations:
            raise FeatureSchemaError("migration path is ambiguous for entity and source version")
        self.migrations[key] = migration

    def migrate(self, entity: str, from_version: int, to_version: int,
                payload: dict[str, Any]) -> tuple[dict[str, Any], MigrationReceipt]:
        if (not entity.strip() or type(from_version) is not int or type(to_version) is not int
                or to_version < from_version):
            raise FeatureSchemaError("migration entity and ordered schema versions are required")
        original = dict(payload)
        current = dict(payload)
        hashes: list[str] = []
        version = from_version
        while version < to_version:
            migration = self.migrations.get((entity, version))
            if migration is None:
                raise FeatureSchemaError(f"no checksummed migration from {entity} schema {version}")
            current = migration.apply(current)
            hashes.append(migration.sha256)
            version = migration.to_version
        receipt = MigrationReceipt(entity, from_version, to_version, _digest(original),
                                   _digest(current), tuple(hashes))
        return current, receipt


@dataclass(frozen=True, slots=True)
class CorrectionInvalidation:
    correction_id: str
    source_id: str
    previous_sha256: str
    replacement_sha256: str
    recorded_at: datetime
    invalidated_snapshot_ids: tuple[str, ...]
    receipt_sha256: str


@dataclass
class FeatureLineageIndex:
    """In-memory source-hash index; old snapshots stay immutable and auditable."""

    _snapshots: dict[str, tuple[str, frozenset[tuple[str, str]]]] = field(default_factory=dict)
    _invalidated: set[str] = field(default_factory=set)
    _corrections: dict[str, CorrectionInvalidation] = field(default_factory=dict)

    def register(self, snapshot: FeatureSnapshot) -> None:
        if not isinstance(snapshot, FeatureSnapshot):
            raise FeatureSchemaError("a verified FeatureSnapshot is required")
        snapshot_hash = snapshot.snapshot_sha256
        dependencies = frozenset(
            (source.source_id, source.sha256)
            for feature in snapshot.features for source in feature.source_hashes
        )
        existing = self._snapshots.get(snapshot.snapshot_id)
        current = (snapshot_hash, dependencies)
        if existing is not None and existing != current:
            raise FeatureSchemaError("snapshot identity is immutable")
        self._snapshots[snapshot.snapshot_id] = current

    def invalidate_correction(self, *, correction_id: str, source_id: str,
                              previous_sha256: str, replacement_sha256: str,
                              recorded_at: datetime) -> CorrectionInvalidation:
        if not all(isinstance(value, str) and value.strip()
                   for value in (correction_id, source_id)):
            raise FeatureSchemaError("correction and source identities are required")
        if (not _SHA256.fullmatch(previous_sha256) or not _SHA256.fullmatch(replacement_sha256)
                or previous_sha256 == replacement_sha256):
            raise FeatureSchemaError("correction requires distinct valid old and replacement SHA-256 hashes")
        at = _aware(recorded_at, "recorded_at")
        prior = self._corrections.get(correction_id)
        if prior is not None:
            if (prior.source_id, prior.previous_sha256, prior.replacement_sha256, prior.recorded_at) != (
                    source_id, previous_sha256, replacement_sha256, at):
                raise FeatureSchemaError("correction identity was reused with conflicting content")
            return prior
        invalidated = tuple(sorted(
            snapshot_id for snapshot_id, (_, dependencies) in self._snapshots.items()
            if (source_id, previous_sha256) in dependencies
        ))
        body = {"correction_id": correction_id, "source_id": source_id,
                "previous_sha256": previous_sha256, "replacement_sha256": replacement_sha256,
                "recorded_at": at.isoformat(), "invalidated_snapshot_ids": invalidated}
        receipt = CorrectionInvalidation(correction_id, source_id, previous_sha256,
                                         replacement_sha256, at, invalidated, _digest(body))
        self._invalidated.update(invalidated)
        self._corrections[correction_id] = receipt
        return receipt

    def is_valid(self, snapshot_id: str) -> bool:
        if snapshot_id not in self._snapshots:
            raise KeyError(snapshot_id)
        return snapshot_id not in self._invalidated


__all__ = ["CorrectionInvalidation", "FeatureLineageIndex", "FeatureMigrationRegistry",
           "FeatureSchemaError", "FeatureSchemaMigration", "MigrationOperation",
           "MigrationReceipt"]
