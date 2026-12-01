"""Immutable content-addressed archive for offline-RL trial evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_ARTIFACT_ROLES = frozenset({
    "WEIGHTS", "DATA_LINEAGE", "OPTIMIZER_STATE", "MODEL_CARD", "AUDIT_FINDINGS",
})


class TrialArchiveError(ValueError):
    """Invalid trial archive input or integrity failure."""


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _canonical(payload: object) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


@dataclass(frozen=True, slots=True)
class TrialArtifact:
    role: str
    name: str
    payload: bytes


@dataclass(frozen=True, slots=True)
class ArchivedTrial:
    trial_id: str
    artifact_count: int
    manifest_sha256: str
    artifact_sha256: tuple[str, ...]
    archive_path: str


class TrialArtifactArchive:
    """Filesystem archive with immutable blobs and one atomically published manifest."""

    def __init__(self, root: Path) -> None:
        if not isinstance(root, Path):
            raise TrialArchiveError("archive root must be a pathlib.Path")
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve(strict=True)

    def archive_trial(self, *, trial_id: str, artifacts: tuple[TrialArtifact, ...]) -> ArchivedTrial:
        if not isinstance(trial_id, str) or not trial_id.strip():
            raise TrialArchiveError("trial identity is required")
        if not isinstance(artifacts, tuple) or not artifacts:
            raise TrialArchiveError("immutable nonempty artifact tuple is required")
        roles: set[str] = set()
        descriptors: list[dict[str, str | int]] = []
        payload_by_hash: dict[str, bytes] = {}
        for artifact in artifacts:
            if not isinstance(artifact, TrialArtifact):
                raise TrialArchiveError("typed trial artifacts are required")
            if artifact.role not in REQUIRED_ARTIFACT_ROLES:
                raise TrialArchiveError(f"unsupported required artifact role: {artifact.role}")
            if artifact.role in roles:
                raise TrialArchiveError(f"duplicate required artifact role: {artifact.role}")
            if not isinstance(artifact.name, str) or not artifact.name.strip():
                raise TrialArchiveError("artifact name is required")
            if not isinstance(artifact.payload, bytes) or not artifact.payload:
                raise TrialArchiveError("artifact payload must be nonempty bytes")
            roles.add(artifact.role)
            digest = _sha256(artifact.payload)
            payload_by_hash[digest] = artifact.payload
            descriptors.append({"role": artifact.role, "name": artifact.name,
                                "sha256": digest, "size_bytes": len(artifact.payload)})
        missing = REQUIRED_ARTIFACT_ROLES - roles
        if missing:
            raise TrialArchiveError(f"required trial artifacts are missing: {', '.join(sorted(missing))}")

        trial_key = hashlib.sha256(trial_id.encode("utf-8")).hexdigest()
        blob_root = self._inside_root(self.root / "blobs")
        trial_root = self._inside_root(self.root / "trials")
        blob_root.mkdir(parents=True, exist_ok=True)
        trial_root.mkdir(parents=True, exist_ok=True)
        manifest_path = self._inside_root(trial_root / f"{trial_key}.json")
        if manifest_path.exists():
            raise TrialArchiveError("trial identity already has an immutable archived manifest")
        for digest, payload in payload_by_hash.items():
            blob_path = self._inside_root(blob_root / digest[:2] / digest[2:])
            blob_path.parent.mkdir(parents=True, exist_ok=True)
            if blob_path.exists():
                if _sha256(blob_path.read_bytes()) != digest:
                    raise TrialArchiveError("existing content-addressed blob failed integrity check")
                continue
            self._write_exclusive(blob_path, payload)

        manifest = {
            "schema": "fb.learning.trial_archive.v1", "trial_id": trial_id,
            "required_roles": sorted(REQUIRED_ARTIFACT_ROLES),
            "artifacts": sorted(descriptors, key=lambda item: str(item["role"])),
        }
        manifest_bytes = _canonical(manifest)
        # Exclusive creation makes manifest publication the immutable commit point.
        self._write_exclusive(manifest_path, manifest_bytes)
        return ArchivedTrial(trial_id, len(descriptors), _sha256(manifest_bytes),
                             tuple(sorted(payload_by_hash)), str(manifest_path))

    def verify_trial(self, trial_id: str) -> ArchivedTrial:
        if not isinstance(trial_id, str) or not trial_id.strip():
            raise TrialArchiveError("trial identity is required")
        key = hashlib.sha256(trial_id.encode("utf-8")).hexdigest()
        manifest_path = self._inside_root(self.root / "trials" / f"{key}.json")
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes)
        except (OSError, json.JSONDecodeError) as exc:
            raise TrialArchiveError("trial manifest is missing or malformed") from exc
        if manifest.get("schema") != "fb.learning.trial_archive.v1" or manifest.get("trial_id") != trial_id:
            raise TrialArchiveError("manifest identity or schema mismatch")
        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, list):
            raise TrialArchiveError("manifest artifact list is malformed")
        roles = {item.get("role") for item in artifacts if isinstance(item, dict)}
        if roles != REQUIRED_ARTIFACT_ROLES:
            raise TrialArchiveError("manifest does not contain every required artifact role")
        hashes: list[str] = []
        for item in artifacts:
            digest = item.get("sha256")
            if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
                raise TrialArchiveError("artifact digest is malformed")
            path = self._inside_root(self.root / "blobs" / digest[:2] / digest[2:])
            try:
                payload = path.read_bytes()
            except OSError as exc:
                raise TrialArchiveError("artifact blob is missing") from exc
            if _sha256(payload) != digest or len(payload) != item.get("size_bytes"):
                raise TrialArchiveError("artifact blob digest or size mismatch")
            hashes.append(digest)
        return ArchivedTrial(trial_id, len(artifacts), _sha256(manifest_bytes),
                             tuple(sorted(hashes)), str(manifest_path))

    def _inside_root(self, path: Path) -> Path:
        resolved = path.resolve(strict=False)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise TrialArchiveError("archive path escaped configured root") from exc
        return resolved

    @staticmethod
    def _write_exclusive(path: Path, payload: bytes) -> None:
        try:
            with path.open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError as exc:
            raise TrialArchiveError("immutable archive path already exists") from exc


__all__ = ["ArchivedTrial", "REQUIRED_ARTIFACT_ROLES", "TrialArtifact",
           "TrialArtifactArchive", "TrialArchiveError"]
