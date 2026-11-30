from __future__ import annotations

import hashlib
import json

import pytest

from financial_brain.learning.trial_archive import (
    REQUIRED_ARTIFACT_ROLES,
    TrialArtifact,
    TrialArtifactArchive,
    TrialArchiveError,
)


def _artifacts():
    return tuple(TrialArtifact(role, f"{role.lower()}.json", f"payload:{role}".encode())
                 for role in sorted(REQUIRED_ARTIFACT_ROLES))


def test_complete_trial_is_archived_content_addressed_and_verifiable(tmp_path):
    archive = TrialArtifactArchive(tmp_path / "archive")
    receipt = archive.archive_trial(trial_id="trial-001", artifacts=_artifacts())
    verified = archive.verify_trial("trial-001")
    assert receipt == verified
    assert receipt.artifact_count == len(REQUIRED_ARTIFACT_ROLES)
    assert all(len(value) == 64 for value in receipt.artifact_sha256)


def test_trial_archive_rejects_missing_duplicate_and_repeated_trials(tmp_path):
    archive = TrialArtifactArchive(tmp_path / "archive")
    with pytest.raises(TrialArchiveError, match="missing"):
        archive.archive_trial(trial_id="incomplete", artifacts=_artifacts()[:-1])
    artifacts = _artifacts()
    with pytest.raises(TrialArchiveError, match="duplicate"):
        archive.archive_trial(trial_id="duplicate-role", artifacts=artifacts + (artifacts[0],))
    archive.archive_trial(trial_id="same", artifacts=artifacts)
    with pytest.raises(TrialArchiveError, match="already"):
        archive.archive_trial(trial_id="same", artifacts=artifacts)


def test_verification_detects_modified_blob_and_missing_manifest(tmp_path):
    archive = TrialArtifactArchive(tmp_path / "archive")
    receipt = archive.archive_trial(trial_id="trial-tamper", artifacts=_artifacts())
    digest = receipt.artifact_sha256[0]
    blob = tmp_path / "archive" / "blobs" / digest[:2] / digest[2:]
    blob.write_bytes(b"tampered")
    with pytest.raises(TrialArchiveError, match="mismatch"):
        archive.verify_trial("trial-tamper")
    with pytest.raises(TrialArchiveError, match="missing"):
        archive.verify_trial("not-there")


def test_manifest_contains_required_artifact_roles_and_data_hashes(tmp_path):
    archive = TrialArtifactArchive(tmp_path / "archive")
    receipt = archive.archive_trial(trial_id="trial-schema", artifacts=_artifacts())
    manifest = json.loads((tmp_path / "archive" / "trials" / f"{hashlib.sha256(b'trial-schema').hexdigest()}.json").read_text())
    assert set(manifest["required_roles"]) == REQUIRED_ARTIFACT_ROLES
    assert {item["role"] for item in manifest["artifacts"]} == REQUIRED_ARTIFACT_ROLES
    assert receipt.manifest_sha256


def test_invalid_root_and_empty_payload_rejected(tmp_path):
    with pytest.raises(TrialArchiveError, match="Path"):
        TrialArtifactArchive("not-a-path")
    artifacts = list(_artifacts())
    artifacts[0] = TrialArtifact(artifacts[0].role, artifacts[0].name, b"")
    with pytest.raises(TrialArchiveError, match="nonempty"):
        TrialArtifactArchive(tmp_path / "archive").archive_trial(trial_id="empty", artifacts=tuple(artifacts))
