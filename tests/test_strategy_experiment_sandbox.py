import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from financial_brain.research.oci_sandbox import build_oci_command
from financial_brain.research.strategy_experiment_sandbox import (
    ExperimentPhase, ExperimentSandboxError, ExperimentTask, ResearchArtifact,
    ResearchArtifactRole, ResearchDatasetManifest, build_experiment_sandbox_request,
)
from financial_brain.research.strategy_preregistration import ProtectedBacktestPermit
from test_strategy_grammar import _grammar


IMAGE = "registry.example/research@sha256:" + "a" * 64
PROTOCOL = "b" * 64


class _VerifiedLedger:
    def __init__(self):
        self.calls = []

    def verify_protected_backtest_permit(self, permit, grammar, **kwargs):
        self.calls.append((permit, grammar, kwargs))
        return True


def _manifest(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, content in (("features.json", b'{"close":[1,2]}'),
                          ("train.json", b'{"label":[0,1]}'),
                          ("validation.json", b'{"label":[1,0]}'),
                          ("test.json", b'{"label":[0,1]}')):
        (tmp_path / name).write_bytes(content)
        files[name] = hashlib.sha256(content).hexdigest()
    return ResearchDatasetManifest("nse-2026-pit", (
        ResearchArtifact("features", "features.json", files["features.json"],
                         ResearchArtifactRole.FEATURE_DATA, True, ("close",)),
        ResearchArtifact("train-labels", "train.json", files["train.json"],
                         ResearchArtifactRole.TRAINING_LABELS, True),
        ResearchArtifact("validation-labels", "validation.json", files["validation.json"],
                         ResearchArtifactRole.VALIDATION_LABELS, True),
        ResearchArtifact("test-labels", "test.json", files["test.json"],
                         ResearchArtifactRole.TEST_LABELS, True),
    ))


def _task(task="construct_candidates"):
    grammar = _grammar()
    return grammar, ExperimentTask(grammar.sha256(), ("close",), 42, 250, task)


def _request(tmp_path, phase, *, ledger=None, permit=None, task_name=None):
    manifest = _manifest(tmp_path)
    grammar, task = _task(task_name or {
        ExperimentPhase.CONSTRUCTION: "construct_candidates",
        ExperimentPhase.VALIDATION: "validate_candidate",
        ExperimentPhase.FINAL_TEST: "final_test",
    }[phase])
    request = build_experiment_sandbox_request(
        phase=phase, manifest=manifest, dataset_root=tmp_path, task=task, grammar=grammar,
        image=IMAGE, module="trusted_worker", handler="run",
        evaluation_protocol_sha256=PROTOCOL,
        decision_at=datetime(2026, 11, 30, tzinfo=UTC), ledger=ledger, permit=permit,
        import_allowlist=("trusted_worker", "json", "math"),
    )
    return request, manifest, grammar


def test_construction_sandbox_never_mounts_validation_or_test_labels(tmp_path):
    request, _, _ = _request(tmp_path, ExperimentPhase.CONSTRUCTION)
    assert len(request.input_files) == 2
    payload = json.loads(json.dumps(request.payload))
    mounted_roles = {row["role"] for row in payload["mounted_artifacts"]}
    assert mounted_roles == {"FEATURE_DATA", "TRAINING_LABELS"}
    argv = build_oci_command(request, "docker", "experiment")
    assert "--network=none" in argv and "--read-only" in argv
    assert not any("validation.json" in arg or "test.json" in arg for arg in argv)


@pytest.mark.parametrize("phase", [ExperimentPhase.VALIDATION, ExperimentPhase.FINAL_TEST])
def test_protected_labels_require_a_preregistered_backtest_permit(tmp_path, phase):
    with pytest.raises(ExperimentSandboxError, match="requires protected preregistration"):
        _request(tmp_path, phase)


def test_verified_preregistration_unlocks_only_the_phase_appropriate_labels(tmp_path):
    ledger = _VerifiedLedger()
    permit = ProtectedBacktestPermit("1" * 64, "2" * 64, "3" * 64, "4" * 64,
                                     datetime(2026, 1, 1, tzinfo=UTC))
    validation, manifest, grammar = _request(
        tmp_path / "validation", ExperimentPhase.VALIDATION, ledger=ledger, permit=permit,
    )
    validation_roles = {row["role"] for row in validation.payload["mounted_artifacts"]}
    assert "VALIDATION_LABELS" in validation_roles and "TEST_LABELS" not in validation_roles
    assert ledger.calls[-1][2]["dataset_manifest_sha256"] == manifest.sha256()
    assert ledger.calls[-1][1] is grammar

    final_test, _, _ = _request(
        tmp_path / "test", ExperimentPhase.FINAL_TEST, ledger=ledger, permit=permit,
    )
    test_roles = {row["role"] for row in final_test.payload["mounted_artifacts"]}
    assert "TEST_LABELS" in test_roles


def test_modified_artifact_and_phase_task_mismatch_are_rejected(tmp_path):
    manifest = _manifest(tmp_path)
    (tmp_path / "features.json").write_text("{}", encoding="utf-8")
    grammar, task = _task()
    with pytest.raises(ExperimentSandboxError, match="hash/identity"):
        build_experiment_sandbox_request(
            phase=ExperimentPhase.CONSTRUCTION, manifest=manifest, dataset_root=tmp_path,
            task=task, grammar=grammar, image=IMAGE, module="trusted_worker", handler="run",
            evaluation_protocol_sha256=PROTOCOL, decision_at=datetime(2026, 11, 30, tzinfo=UTC),
        )
    with pytest.raises(ExperimentSandboxError, match="does not match"):
        _request(tmp_path / "other", ExperimentPhase.CONSTRUCTION, task_name="final_test")
