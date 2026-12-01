import hashlib
from pathlib import Path

import pytest

from financial_brain.research.oci_sandbox import SandboxResult
from financial_brain.research.strategy_test_reviewer import (
    FalsificationProbe, IndependentReviewConfig, ReviewInputRole,
    ReviewVerdict, TestReviewArtifact as ReviewInputArtifact,
    TestReviewError as ReviewError, build_independent_review_request,
    run_independent_test_review, validate_independent_review_result,
)


IMAGE = "registry.example/reviewer@sha256:" + "a" * 64


def _config(**overrides):
    values = {
        "candidate_id": "candidate-1", "candidate_generator_id": "generator-agent",
        "candidate_generator_sha256": "b" * 64, "reviewer_id": "test-reviewer-agent",
        "reviewer_code_sha256": "c" * 64, "image": IMAGE,
        "module": "financial_brain.research.reviewer_worker", "handler": "review",
    }
    values.update(overrides)
    return IndependentReviewConfig(**values)


def _artifacts(tmp_path: Path):
    rows = []
    for name, content, role in (
        ("candidate.py", b"def signal(x): return x\n", ReviewInputRole.CANDIDATE_SOURCE),
        ("test_candidate.py", b"def test_boundary(): assert True\n", ReviewInputRole.GENERATED_TESTS),
        ("features.json", b'{"close":[1,2,3]}', ReviewInputRole.POINT_IN_TIME_FEATURES),
    ):
        (tmp_path / name).write_bytes(content)
        rows.append(ReviewInputArtifact(name, name, hashlib.sha256(content).hexdigest(), role))
    return tuple(rows)


def _worker_result(config=None, *, defect: bool = True, blocked: bool = False,
                   candidate_source_sha256: str = "d" * 64,
                   generated_tests_sha256: str = "e" * 64):
    cfg = config or _config()
    probes = []
    for index, probe in enumerate(FalsificationProbe):
        disposition = "BLOCKED" if blocked and index == 0 else \
            "DEFECT_FOUND" if defect and index == 1 else "SURVIVED"
        probes.append({
            "probe": probe.value, "disposition": disposition,
            "evidence_sha256": f"{index + 1:064x}",
            "findings": ["future bar accepted by generated feature test"]
                if disposition == "DEFECT_FOUND" else [],
            "blocked_reason": "fixture unavailable" if disposition == "BLOCKED" else None,
        })
    return {
        "schema": "fb.independent_test_review.v1", "candidate_id": cfg.candidate_id,
        "candidate_generator_id": cfg.candidate_generator_id,
        "candidate_generator_sha256": cfg.candidate_generator_sha256,
        "reviewer_id": cfg.reviewer_id, "reviewer_code_sha256": cfg.reviewer_code_sha256,
        "candidate_source_sha256": candidate_source_sha256,
        "generated_tests_sha256": generated_tests_sha256,
        "probes": probes,
    }


def test_review_request_uses_separate_reviewer_and_only_nonsensitive_inputs(tmp_path):
    config = _config()
    request = build_independent_review_request(
        config=config, artifacts=_artifacts(tmp_path), artifact_root=tmp_path,
        feature_manifest_sha256="f" * 64,
    )
    assert len(request.input_files) == 3
    assert request.payload["required_probes"] == [probe.value for probe in FalsificationProbe]
    assert {row["role"] for row in request.payload["input_roles"]} == {role.value for role in ReviewInputRole}
    assert request.import_allowlist[0] == config.module
    assert "financial_brain" not in request.import_allowlist
    with pytest.raises(ReviewError, match="must differ"):
        _config(reviewer_code_sha256="b" * 64)
    with pytest.raises(ReviewError, match="identity must be independent"):
        _config(reviewer_id="generator-agent")


def test_review_result_documents_defects_and_all_falsification_attempts():
    config = _config()
    result = _worker_result(config)
    review = validate_independent_review_result(
        result, config, candidate_source_sha256="d" * 64, generated_tests_sha256="e" * 64,
    )
    assert review.verdict is ReviewVerdict.DEFECTS_FOUND
    assert review.defects == ("future bar accepted by generated feature test",)
    assert len(review.probe_dispositions) == len(FalsificationProbe)
    assert review.verify_hash()


def test_missing_probes_malformed_defects_and_blocked_attempts_fail_or_remain_incomplete():
    config = _config()
    raw = _worker_result(config)
    with pytest.raises(ReviewError, match="every required"):
        validate_independent_review_result({**raw, "probes": raw["probes"][:-1]}, config,
            candidate_source_sha256="d" * 64, generated_tests_sha256="e" * 64)
    raw = _worker_result(config)
    raw["probes"][1]["findings"] = []
    with pytest.raises(ReviewError, match="must document"):
        validate_independent_review_result(raw, config,
            candidate_source_sha256="d" * 64, generated_tests_sha256="e" * 64)
    blocked = validate_independent_review_result(_worker_result(config, defect=False, blocked=True), config,
        candidate_source_sha256="d" * 64, generated_tests_sha256="e" * 64)
    assert blocked.verdict is ReviewVerdict.INCOMPLETE


def test_run_path_validates_actual_sandbox_worker_response(monkeypatch, tmp_path):
    config = _config()
    request = build_independent_review_request(config=config, artifacts=_artifacts(tmp_path),
        artifact_root=tmp_path, feature_manifest_sha256="f" * 64)
    monkeypatch.setattr("financial_brain.research.strategy_test_reviewer.run_sandboxed",
        lambda *_args, **_kwargs: SandboxResult("COMPLETED", 0, _worker_result(
            config, candidate_source_sha256=request.payload["candidate_source_sha256"],
            generated_tests_sha256=request.payload["generated_tests_sha256"],
        )))
    review = run_independent_test_review(request, config)
    assert review.verdict is ReviewVerdict.DEFECTS_FOUND
