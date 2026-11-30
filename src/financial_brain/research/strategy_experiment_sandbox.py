"""Build isolated experiment requests with preregistration-gated label mounts."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from financial_brain.research.oci_sandbox import SandboxLimits, SandboxRequest
from financial_brain.research.strategy_grammar import StrategyGrammar
from financial_brain.research.strategy_preregistration import ProtectedBacktestPermit, ProtectedLedger


class ExperimentSandboxError(PermissionError):
    """Experiment inputs are not approved for the requested sandbox phase."""


class ExperimentPhase(StrEnum):
    CONSTRUCTION = "CONSTRUCTION"
    VALIDATION = "VALIDATION"
    FINAL_TEST = "FINAL_TEST"


class ResearchArtifactRole(StrEnum):
    FEATURE_DATA = "FEATURE_DATA"
    TRAINING_LABELS = "TRAINING_LABELS"
    VALIDATION_LABELS = "VALIDATION_LABELS"
    TEST_LABELS = "TEST_LABELS"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise ExperimentSandboxError(f"{name} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class ResearchArtifact:
    artifact_id: str
    relative_path: str
    sha256: str
    role: ResearchArtifactRole
    point_in_time_safe: bool
    feature_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.artifact_id, str) or not self.artifact_id.strip():
            raise ExperimentSandboxError("research artifact ID is required")
        if (not isinstance(self.relative_path, str) or not self.relative_path.strip()
                or Path(self.relative_path).is_absolute()
                or ".." in Path(self.relative_path).parts):
            raise ExperimentSandboxError("research artifact path must be a safe relative path")
        _sha(self.sha256, "research artifact hash")
        if not isinstance(self.role, ResearchArtifactRole):
            raise ExperimentSandboxError("research artifact role must be typed")
        if type(self.point_in_time_safe) is not bool:
            raise ExperimentSandboxError("point-in-time safety flag must be boolean")
        if self.role is ResearchArtifactRole.FEATURE_DATA:
            if not self.point_in_time_safe:
                raise ExperimentSandboxError("feature artifacts must have a point-in-time safety receipt")
            if (not isinstance(self.feature_ids, tuple) or not self.feature_ids
                    or any(not isinstance(row, str) or not row.strip() for row in self.feature_ids)
                    or len(set(self.feature_ids)) != len(self.feature_ids)):
                raise ExperimentSandboxError("feature artifact requires unique feature IDs")
        elif self.feature_ids:
            raise ExperimentSandboxError("label artifacts cannot declare model feature IDs")


@dataclass(frozen=True, slots=True)
class ResearchDatasetManifest:
    dataset_id: str
    artifacts: tuple[ResearchArtifact, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.dataset_id, str) or not self.dataset_id.strip():
            raise ExperimentSandboxError("research dataset ID is required")
        if not isinstance(self.artifacts, tuple) or not self.artifacts:
            raise ExperimentSandboxError("research dataset manifest requires typed artifacts")
        if any(not isinstance(row, ResearchArtifact) for row in self.artifacts):
            raise ExperimentSandboxError("research dataset manifest contains an untyped artifact")
        if (len({row.artifact_id for row in self.artifacts}) != len(self.artifacts)
                or len({row.relative_path for row in self.artifacts}) != len(self.artifacts)):
            raise ExperimentSandboxError("research artifact IDs and paths must be unique")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.research_dataset_manifest.v1", "dataset_id": self.dataset_id,
            "artifacts": [{"artifact_id": row.artifact_id, "relative_path": row.relative_path,
                           "sha256": row.sha256, "role": row.role.value,
                           "point_in_time_safe": row.point_in_time_safe,
                           "feature_ids": list(row.feature_ids)} for row in self.artifacts],
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ExperimentTask:
    candidate_sha256: str
    feature_ids: tuple[str, ...]
    random_seed: int
    maximum_candidate_count: int
    task: str

    def __post_init__(self) -> None:
        _sha(self.candidate_sha256, "candidate grammar hash")
        if (not isinstance(self.feature_ids, tuple) or not self.feature_ids
                or any(not isinstance(row, str) or not row.strip() for row in self.feature_ids)
                or len(set(self.feature_ids)) != len(self.feature_ids)):
            raise ExperimentSandboxError("experiment task requires a unique feature allowlist")
        if type(self.random_seed) is not int or self.random_seed < 0:
            raise ExperimentSandboxError("experiment seed must be a non-negative integer")
        if type(self.maximum_candidate_count) is not int or not 1 <= self.maximum_candidate_count <= 100_000:
            raise ExperimentSandboxError("candidate-generation budget is outside its hard bound")
        if self.task not in {"construct_candidates", "validate_candidate", "final_test"}:
            raise ExperimentSandboxError("experiment task is not allowlisted")

    def body(self) -> dict[str, object]:
        return {"candidate_sha256": self.candidate_sha256, "feature_ids": list(self.feature_ids),
                "random_seed": self.random_seed, "maximum_candidate_count": self.maximum_candidate_count,
                "task": self.task}


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_experiment_sandbox_request(
    *,
    phase: ExperimentPhase,
    manifest: ResearchDatasetManifest,
    dataset_root: Path,
    task: ExperimentTask,
    grammar: StrategyGrammar,
    image: str,
    module: str,
    handler: str,
    evaluation_protocol_sha256: str,
    decision_at: datetime,
    ledger: ProtectedLedger | None = None,
    permit: ProtectedBacktestPermit | None = None,
    import_allowlist: tuple[str, ...] = ("json", "math", "statistics", "decimal"),
    limits: SandboxLimits = SandboxLimits(),
) -> SandboxRequest:
    """Mount only phase-appropriate artifacts; validation/test labels require verified preregistration."""
    if not isinstance(phase, ExperimentPhase) or not isinstance(manifest, ResearchDatasetManifest):
        raise ExperimentSandboxError("typed experiment phase and dataset manifest are required")
    if not isinstance(task, ExperimentTask) or not isinstance(grammar, StrategyGrammar):
        raise ExperimentSandboxError("typed task and candidate grammar are required")
    if grammar.sha256() != task.candidate_sha256:
        raise ExperimentSandboxError("experiment task candidate hash differs from its grammar")
    _sha(evaluation_protocol_sha256, "evaluation protocol hash")
    if not isinstance(decision_at, datetime) or decision_at.tzinfo is None or decision_at.utcoffset() is None:
        raise ExperimentSandboxError("experiment decision time must be timezone-aware")
    root = dataset_root.resolve(strict=True)
    if not root.is_dir():
        raise ExperimentSandboxError("research dataset root must be a directory")
    available_features = {feature for row in manifest.artifacts
                          if row.role is ResearchArtifactRole.FEATURE_DATA for feature in row.feature_ids}
    if not set(task.feature_ids).issubset(available_features):
        raise ExperimentSandboxError("experiment task requested a feature outside the dataset manifest")

    preregistered = phase is not ExperimentPhase.CONSTRUCTION
    expected_task = {
        ExperimentPhase.CONSTRUCTION: "construct_candidates",
        ExperimentPhase.VALIDATION: "validate_candidate",
        ExperimentPhase.FINAL_TEST: "final_test",
    }[phase]
    if task.task != expected_task:
        raise ExperimentSandboxError("experiment task does not match the requested sandbox phase")
    if preregistered:
        if ledger is None or permit is None:
            raise ExperimentSandboxError("validation/test label access requires protected preregistration authorization")
        try:
            authorized = ledger.verify_protected_backtest_permit(
                permit, grammar, dataset_manifest_sha256=manifest.sha256(),
                evaluation_protocol_sha256=evaluation_protocol_sha256, decision_at=decision_at,
            )
        except (TypeError, ValueError, PermissionError) as exc:
            raise ExperimentSandboxError(f"protected preregistration verification failed: {exc}") from exc
        if authorized is not True:
            raise ExperimentSandboxError("protected preregistration permit did not verify")

    allowed_roles = {
        ExperimentPhase.CONSTRUCTION: {ResearchArtifactRole.FEATURE_DATA, ResearchArtifactRole.TRAINING_LABELS},
        ExperimentPhase.VALIDATION: {ResearchArtifactRole.FEATURE_DATA, ResearchArtifactRole.TRAINING_LABELS,
                                     ResearchArtifactRole.VALIDATION_LABELS},
        ExperimentPhase.FINAL_TEST: {ResearchArtifactRole.FEATURE_DATA, ResearchArtifactRole.TRAINING_LABELS,
                                     ResearchArtifactRole.VALIDATION_LABELS, ResearchArtifactRole.TEST_LABELS},
    }[phase]
    if phase is ExperimentPhase.VALIDATION and not any(
        row.role is ResearchArtifactRole.VALIDATION_LABELS for row in manifest.artifacts
    ):
        raise ExperimentSandboxError("validation phase requires a separately classified validation-label artifact")
    if phase is ExperimentPhase.FINAL_TEST and not any(
        row.role is ResearchArtifactRole.TEST_LABELS for row in manifest.artifacts
    ):
        raise ExperimentSandboxError("final-test phase requires a separately classified test-label artifact")

    mounted: list[Path] = []
    mounted_artifacts: list[dict[str, str]] = []
    for artifact in manifest.artifacts:
        if artifact.role not in allowed_roles:
            continue
        if artifact.role in (ResearchArtifactRole.VALIDATION_LABELS, ResearchArtifactRole.TEST_LABELS) \
                and not preregistered:
            raise ExperimentSandboxError("protected labels cannot be mounted before preregistration")
        path = (root / artifact.relative_path).resolve(strict=True)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ExperimentSandboxError("research artifact resolved outside its dataset root") from exc
        current = root
        for component in Path(artifact.relative_path).parts:
            current = current / component
            if current.is_symlink():
                raise ExperimentSandboxError("research artifact symlinks are prohibited")
        if not path.is_file() or _file_sha256(path) != artifact.sha256:
            raise ExperimentSandboxError(f"research artifact hash/identity does not match manifest: {artifact.artifact_id}")
        mounted.append(path)
        mounted_artifacts.append({"artifact_id": artifact.artifact_id,
                                  "role": artifact.role.value, "sha256": artifact.sha256})
    if not any(row.role is ResearchArtifactRole.FEATURE_DATA for row in manifest.artifacts
               if row.role in allowed_roles):
        raise ExperimentSandboxError("sandbox phase requires point-in-time feature data")
    payload = {
        "schema": "fb.experiment_sandbox_task.v1", "phase": phase.value,
        "dataset_id": manifest.dataset_id, "dataset_manifest_sha256": manifest.sha256(),
        "evaluation_protocol_sha256": evaluation_protocol_sha256,
        "task": task.body(), "candidate_grammar": json.loads(grammar.canonical_json()),
        "mounted_artifacts": mounted_artifacts,
    }
    return SandboxRequest(image=image, module=module, handler=handler, payload=payload,
                          input_files=tuple(mounted), import_allowlist=import_allowlist, limits=limits)


__all__ = ["ExperimentPhase", "ExperimentSandboxError", "ExperimentTask",
           "ResearchArtifact", "ResearchArtifactRole", "ResearchDatasetManifest",
           "build_experiment_sandbox_request"]
