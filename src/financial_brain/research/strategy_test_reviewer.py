"""Independent first-line falsification review for generated strategy tests."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from financial_brain.research.oci_sandbox import (
    SandboxLimits, SandboxRequest, SandboxResult, build_oci_command, run_sandboxed,
)


class TestReviewError(ValueError):
    """Independent review request or result violates its evidence contract."""


class FalsificationProbe(StrEnum):
    BOUNDARY_AND_INVALID_INPUTS = "BOUNDARY_AND_INVALID_INPUTS"
    POINT_IN_TIME_AND_LOOKAHEAD = "POINT_IN_TIME_AND_LOOKAHEAD"
    COSTS_AND_NET_PNL = "COSTS_AND_NET_PNL"
    MISSING_DELISTED_AND_SUSPENDED_DATA = "MISSING_DELISTED_AND_SUSPENDED_DATA"
    REPRODUCIBILITY_AND_SEARCH_BUDGET = "REPRODUCIBILITY_AND_SEARCH_BUDGET"


class ProbeDisposition(StrEnum):
    DEFECT_FOUND = "DEFECT_FOUND"
    SURVIVED = "SURVIVED"
    BLOCKED = "BLOCKED"


class ReviewVerdict(StrEnum):
    DEFECTS_FOUND = "DEFECTS_FOUND"
    NO_DEFECTS_FOUND = "NO_DEFECTS_FOUND"
    INCOMPLETE = "INCOMPLETE"


class ReviewInputRole(StrEnum):
    CANDIDATE_SOURCE = "CANDIDATE_SOURCE"
    GENERATED_TESTS = "GENERATED_TESTS"
    POINT_IN_TIME_FEATURES = "POINT_IN_TIME_FEATURES"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise TestReviewError(f"{name} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class TestReviewArtifact:
    artifact_id: str
    relative_path: str
    sha256: str
    role: ReviewInputRole

    def __post_init__(self) -> None:
        if not isinstance(self.artifact_id, str) or not self.artifact_id.strip():
            raise TestReviewError("review input artifact ID is required")
        if (not isinstance(self.relative_path, str) or not self.relative_path.strip()
                or Path(self.relative_path).is_absolute() or ".." in Path(self.relative_path).parts):
            raise TestReviewError("review artifact path must be a safe relative path")
        _sha(self.sha256, "review artifact hash")
        if not isinstance(self.role, ReviewInputRole):
            raise TestReviewError("review input role must be typed")


@dataclass(frozen=True, slots=True)
class IndependentReviewConfig:
    candidate_id: str
    candidate_generator_id: str
    candidate_generator_sha256: str
    reviewer_id: str
    reviewer_code_sha256: str
    image: str
    module: str
    handler: str

    def __post_init__(self) -> None:
        for value, name in ((self.candidate_id, "candidate ID"),
                            (self.candidate_generator_id, "candidate generator ID"),
                            (self.reviewer_id, "reviewer ID"),
                            (self.module, "reviewer module"), (self.handler, "reviewer handler")):
            if not isinstance(value, str) or not value.strip():
                raise TestReviewError(f"{name} is required")
        if self.candidate_generator_id == self.reviewer_id:
            raise TestReviewError("reviewer identity must be independent of the candidate generator")
        _sha(self.candidate_generator_sha256, "candidate generator code hash")
        _sha(self.reviewer_code_sha256, "reviewer code hash")
        if self.candidate_generator_sha256 == self.reviewer_code_sha256:
            raise TestReviewError("reviewer implementation must differ from candidate generator implementation")


@dataclass(frozen=True, slots=True)
class IndependentTestReview:
    candidate_id: str
    candidate_generator_id: str
    candidate_generator_sha256: str
    reviewer_id: str
    reviewer_code_sha256: str
    candidate_source_sha256: str
    generated_tests_sha256: str
    verdict: ReviewVerdict
    probe_dispositions: tuple[tuple[FalsificationProbe, ProbeDisposition], ...]
    defects: tuple[str, ...]
    evidence_sha256: str
    report_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.independent_test_review.v1",
            "candidate_id": self.candidate_id,
            "candidate_generator_id": self.candidate_generator_id,
            "candidate_generator_sha256": self.candidate_generator_sha256,
            "reviewer_id": self.reviewer_id,
            "reviewer_code_sha256": self.reviewer_code_sha256,
            "candidate_source_sha256": self.candidate_source_sha256,
            "generated_tests_sha256": self.generated_tests_sha256,
            "verdict": self.verdict.value,
            "probe_dispositions": [[probe.value, disposition.value]
                                   for probe, disposition in self.probe_dispositions],
            "defects": list(self.defects),
            "evidence_sha256": self.evidence_sha256,
        }

    def verify_hash(self) -> bool:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest() == self.report_sha256


def _artifact_path(root: Path, artifact: TestReviewArtifact) -> Path:
    candidate = root / artifact.relative_path
    current = root
    for part in Path(artifact.relative_path).parts:
        current = current / part
        if current.is_symlink():
            raise TestReviewError("review input symlinks are prohibited")
    path = candidate.resolve(strict=True)
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise TestReviewError("review input resolves outside the declared root") from exc
    if not path.is_file():
        raise TestReviewError("review input must be a regular file")
    if hashlib.sha256(path.read_bytes()).hexdigest() != artifact.sha256:
        raise TestReviewError(f"review input hash differs from manifest: {artifact.artifact_id}")
    return path


def build_independent_review_request(
    *,
    config: IndependentReviewConfig,
    artifacts: tuple[TestReviewArtifact, ...],
    artifact_root: Path,
    feature_manifest_sha256: str,
    limits: SandboxLimits = SandboxLimits(),
) -> SandboxRequest:
    """Create an isolated reviewer request with source, generated tests, and PIT features only."""
    if not isinstance(config, IndependentReviewConfig):
        raise TestReviewError("review request requires typed independent reviewer configuration")
    _sha(feature_manifest_sha256, "point-in-time feature manifest hash")
    if not isinstance(artifacts, tuple) or any(not isinstance(row, TestReviewArtifact) for row in artifacts):
        raise TestReviewError("review inputs must be a typed immutable tuple")
    roles = [row.role for row in artifacts]
    if set(roles) != set(ReviewInputRole) or len(roles) != len(set(roles)):
        raise TestReviewError("review must receive candidate source, generated tests, and features exactly once")
    if len({row.artifact_id for row in artifacts}) != len(artifacts):
        raise TestReviewError("review artifact IDs must be unique")
    root = artifact_root.resolve(strict=True)
    if not root.is_dir():
        raise TestReviewError("review artifact root must be a directory")
    paths = tuple(_artifact_path(root, artifact) for artifact in artifacts)
    by_role = {artifact.role: artifact for artifact in artifacts}
    source = by_role[ReviewInputRole.CANDIDATE_SOURCE]
    tests = by_role[ReviewInputRole.GENERATED_TESTS]
    payload = {
        "schema": "fb.independent_test_review_request.v1",
        "candidate_id": config.candidate_id,
        "candidate_generator_id": config.candidate_generator_id,
        "candidate_generator_sha256": config.candidate_generator_sha256,
        "reviewer_id": config.reviewer_id,
        "reviewer_code_sha256": config.reviewer_code_sha256,
        "candidate_source_sha256": source.sha256,
        "generated_tests_sha256": tests.sha256,
        "feature_manifest_sha256": feature_manifest_sha256,
        "required_probes": [probe.value for probe in FalsificationProbe],
        "input_roles": [{"index": index, "artifact_id": artifact.artifact_id,
                         "role": artifact.role.value, "sha256": artifact.sha256}
                        for index, artifact in enumerate(artifacts)],
    }
    request = SandboxRequest(config.image, config.module, config.handler, payload, paths,
        (config.module, "json", "math", "statistics"), limits)
    # Validate the pinned image, command shape, isolated mount policy, and resource bounds before execution.
    build_oci_command(request, "oci-runtime", "fb-independent-review")
    return request


def validate_independent_review_result(
    raw: object,
    config: IndependentReviewConfig,
    *,
    candidate_source_sha256: str,
    generated_tests_sha256: str,
) -> IndependentTestReview:
    """Validate complete adversarial-probe output and preserve every reported defect."""
    if not isinstance(raw, dict) or raw.get("schema") != "fb.independent_test_review.v1":
        raise TestReviewError("reviewer returned an unsupported report schema")
    expected = {
        "candidate_id": config.candidate_id,
        "candidate_generator_id": config.candidate_generator_id,
        "candidate_generator_sha256": config.candidate_generator_sha256,
        "reviewer_id": config.reviewer_id,
        "reviewer_code_sha256": config.reviewer_code_sha256,
        "candidate_source_sha256": candidate_source_sha256,
        "generated_tests_sha256": generated_tests_sha256,
    }
    if any(raw.get(key) != value for key, value in expected.items()):
        raise TestReviewError("review report is not bound to the configured candidate, generator, and reviewer")
    probes = raw.get("probes")
    if not isinstance(probes, list) or len(probes) != len(FalsificationProbe):
        raise TestReviewError("reviewer must report every required falsification probe exactly once")
    dispositions: list[tuple[FalsificationProbe, ProbeDisposition]] = []
    defects: list[str] = []
    seen: set[FalsificationProbe] = set()
    normalized_probes: list[dict[str, object]] = []
    for probe in probes:
        if not isinstance(probe, dict):
            raise TestReviewError("review probe record must be an object")
        probe_name, disposition_name = probe.get("probe"), probe.get("disposition")
        if not isinstance(probe_name, str) or not isinstance(disposition_name, str):
            raise TestReviewError("review probe and disposition must be strings")
        try:
            name = FalsificationProbe(probe_name)
            disposition = ProbeDisposition(disposition_name)
        except ValueError as exc:
            raise TestReviewError("reviewer reported an unknown probe or disposition") from exc
        if name in seen:
            raise TestReviewError("reviewer duplicated a falsification probe")
        seen.add(name)
        evidence = probe.get("evidence_sha256")
        if not isinstance(evidence, str):
            raise TestReviewError("probe evidence hash must be text")
        _sha(evidence, "probe evidence hash")
        findings = probe.get("findings", [])
        reason = probe.get("blocked_reason")
        if not isinstance(findings, list) or any(not isinstance(row, str) or not row.strip() for row in findings):
            raise TestReviewError("review findings must be explicit non-empty defect descriptions")
        if disposition is ProbeDisposition.DEFECT_FOUND and not findings:
            raise TestReviewError("a defect result must document the defect found")
        if disposition is ProbeDisposition.SURVIVED and findings:
            raise TestReviewError("a survived falsification probe cannot report findings")
        if disposition is ProbeDisposition.BLOCKED and (not isinstance(reason, str) or not reason.strip()):
            raise TestReviewError("blocked probe must document why the attempt could not run")
        dispositions.append((name, disposition))
        defects.extend(findings)
        normalized_probes.append({"probe": name.value, "disposition": disposition.value,
                                  "evidence_sha256": evidence, "findings": findings,
                                  "blocked_reason": reason})
    if seen != set(FalsificationProbe):
        raise TestReviewError("reviewer omitted a required falsification probe")
    if any(disposition is ProbeDisposition.BLOCKED for _, disposition in dispositions):
        verdict = ReviewVerdict.INCOMPLETE
    elif defects:
        verdict = ReviewVerdict.DEFECTS_FOUND
    else:
        verdict = ReviewVerdict.NO_DEFECTS_FOUND
    evidence_body = {"candidate_source_sha256": candidate_source_sha256,
                     "generated_tests_sha256": generated_tests_sha256,
                     "reviewer_code_sha256": config.reviewer_code_sha256,
                     "probes": normalized_probes}
    evidence_sha = hashlib.sha256(json.dumps(evidence_body, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    result = IndependentTestReview(config.candidate_id, config.candidate_generator_id,
        config.candidate_generator_sha256, config.reviewer_id, config.reviewer_code_sha256,
        candidate_source_sha256, generated_tests_sha256, verdict, tuple(dispositions),
        tuple(defects), evidence_sha, "")
    report_sha = hashlib.sha256(json.dumps(result.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return IndependentTestReview(config.candidate_id, config.candidate_generator_id,
        config.candidate_generator_sha256, config.reviewer_id, config.reviewer_code_sha256,
        candidate_source_sha256, generated_tests_sha256, verdict, tuple(dispositions),
        tuple(defects), evidence_sha, report_sha)


def run_independent_test_review(request: SandboxRequest, config: IndependentReviewConfig,
                                *, runtime: str = "docker") -> IndependentTestReview:
    """Execute the independent reviewer in the OCI sandbox and validate its complete report."""
    result: SandboxResult = run_sandboxed(request, runtime=runtime)
    if result.status != "COMPLETED" or not isinstance(result.result, dict):
        raise TestReviewError("independent review worker did not complete with a JSON report")
    return validate_independent_review_result(
        result.result, config,
        candidate_source_sha256=request.payload["candidate_source_sha256"],
        generated_tests_sha256=request.payload["generated_tests_sha256"],
    )


__all__ = ["FalsificationProbe", "IndependentReviewConfig", "IndependentTestReview",
           "ProbeDisposition", "ReviewInputRole", "ReviewVerdict", "TestReviewArtifact",
           "TestReviewError", "build_independent_review_request",
           "run_independent_test_review", "validate_independent_review_result"]
