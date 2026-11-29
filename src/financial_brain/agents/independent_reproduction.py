"""Verify external reproduction of a registered baseline before novelty review.

This module verifies a signed claim against a caller-pinned evaluator trust root. It does
not run strategy code, establish that the trust root is organizationally independent, or
decide whether a candidate is scientifically novel. A valid result only unlocks human
novelty review.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SIGNING_PREFIX = b"FB-INDEPENDENT-BASELINE-REPRODUCTION-V1\n"


class IndependentReproductionError(ValueError):
    """The baseline reproduction evidence cannot unlock novelty review."""


@dataclass(frozen=True)
class BaselineEvidence:
    hypothesis_id: str
    author_id: str
    algorithm_sha256: str
    protocol_sha256: str
    dataset_manifest_sha256: str
    environment_lock_sha256: str
    runner_sha256: str
    result_sha256: str


@dataclass(frozen=True)
class CandidateIdentity:
    hypothesis_id: str
    author_id: str
    algorithm_sha256: str


@dataclass(frozen=True)
class IndependentReproductionReceipt:
    baseline_hypothesis_id: str
    algorithm_sha256: str
    protocol_sha256: str
    dataset_manifest_sha256: str
    environment_lock_sha256: str
    runner_sha256: str
    result_sha256: str
    evaluator_id: str
    key_id: str
    attested_at_utc: str
    signature_b64: str


@dataclass(frozen=True)
class EvaluatorTrustRoot:
    evaluator_id: str
    key_id: str
    public_key_b64: str


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _require_text(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise IndependentReproductionError(f"{label} is required")


def _require_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise IndependentReproductionError(f"{label} must be lowercase SHA-256")


def receipt_body(receipt: IndependentReproductionReceipt) -> dict[str, str]:
    """Return the exact canonical payload covered by an evaluator signature."""
    return {
        "schema": "fb.independent-baseline-reproduction.v1",
        "baseline_hypothesis_id": receipt.baseline_hypothesis_id,
        "algorithm_sha256": receipt.algorithm_sha256,
        "protocol_sha256": receipt.protocol_sha256,
        "dataset_manifest_sha256": receipt.dataset_manifest_sha256,
        "environment_lock_sha256": receipt.environment_lock_sha256,
        "runner_sha256": receipt.runner_sha256,
        "result_sha256": receipt.result_sha256,
        "evaluator_id": receipt.evaluator_id,
        "key_id": receipt.key_id,
        "attested_at_utc": receipt.attested_at_utc,
    }


def receipt_signing_message(receipt: IndependentReproductionReceipt) -> bytes:
    return _SIGNING_PREFIX + _canonical(receipt_body(receipt)).encode("utf-8")


def verify_independent_baseline(
    *,
    candidate: CandidateIdentity,
    baseline: BaselineEvidence,
    receipt: IndependentReproductionReceipt,
    trust_roots: Mapping[tuple[str, str], EvaluatorTrustRoot],
) -> dict[str, Any]:
    """Verify exact baseline reproduction and return a bounded human-review gate.

    The independent evaluator must reproduce the registered baseline algorithm, protocol,
    data, environment, runner and result fingerprints exactly. Only a public key supplied
    through ``trust_roots`` can authenticate the attestation. No default/local key is trusted.
    """
    for value, label in (
        (candidate.hypothesis_id, "candidate hypothesis_id"),
        (candidate.author_id, "candidate author_id"),
        (baseline.hypothesis_id, "baseline hypothesis_id"),
        (baseline.author_id, "baseline author_id"),
        (receipt.evaluator_id, "receipt evaluator_id"),
        (receipt.key_id, "receipt key_id"),
    ):
        _require_text(value, label)
    for value, label in (
        (candidate.algorithm_sha256, "candidate algorithm_sha256"),
        (baseline.algorithm_sha256, "baseline algorithm_sha256"),
        (baseline.protocol_sha256, "baseline protocol_sha256"),
        (baseline.dataset_manifest_sha256, "baseline dataset_manifest_sha256"),
        (baseline.environment_lock_sha256, "baseline environment_lock_sha256"),
        (baseline.runner_sha256, "baseline runner_sha256"),
        (baseline.result_sha256, "baseline result_sha256"),
        (receipt.algorithm_sha256, "receipt algorithm_sha256"),
        (receipt.protocol_sha256, "receipt protocol_sha256"),
        (receipt.dataset_manifest_sha256, "receipt dataset_manifest_sha256"),
        (receipt.environment_lock_sha256, "receipt environment_lock_sha256"),
        (receipt.runner_sha256, "receipt runner_sha256"),
        (receipt.result_sha256, "receipt result_sha256"),
    ):
        _require_digest(value, label)

    if candidate.hypothesis_id == baseline.hypothesis_id:
        raise IndependentReproductionError("candidate must be a new hypothesis, distinct from its baseline")
    if candidate.algorithm_sha256 == baseline.algorithm_sha256:
        raise IndependentReproductionError("candidate algorithm must differ from the registered baseline")
    if receipt.baseline_hypothesis_id != baseline.hypothesis_id:
        raise IndependentReproductionError("receipt identifies a different baseline hypothesis")
    if receipt.evaluator_id in {candidate.author_id, baseline.author_id}:
        raise IndependentReproductionError("baseline evaluator must differ from candidate and baseline authors")

    expected = {
        "algorithm_sha256": baseline.algorithm_sha256,
        "protocol_sha256": baseline.protocol_sha256,
        "dataset_manifest_sha256": baseline.dataset_manifest_sha256,
        "environment_lock_sha256": baseline.environment_lock_sha256,
        "runner_sha256": baseline.runner_sha256,
        "result_sha256": baseline.result_sha256,
    }
    actual = {key: getattr(receipt, key) for key in expected}
    mismatches = [key for key in expected if actual[key] != expected[key]]
    if mismatches:
        raise IndependentReproductionError(
            "independent reproduction does not match registered baseline: " + ", ".join(mismatches)
        )

    if not isinstance(receipt.attested_at_utc, str) or not receipt.attested_at_utc.endswith("Z"):
        raise IndependentReproductionError("attested_at_utc must be an explicit UTC timestamp ending in Z")
    try:
        attested_at = datetime.fromisoformat(receipt.attested_at_utc[:-1] + "+00:00")
    except ValueError as exc:
        raise IndependentReproductionError("attested_at_utc must be a valid ISO-8601 timestamp") from exc
    if attested_at.utcoffset() != timezone.utc.utcoffset(attested_at):
        raise IndependentReproductionError("attested_at_utc must use UTC")
    try:
        key = trust_roots[(receipt.evaluator_id, receipt.key_id)]
    except (KeyError, TypeError) as exc:
        raise IndependentReproductionError("evaluator key is not present in the pinned trust roots") from exc
    if key.evaluator_id != receipt.evaluator_id or key.key_id != receipt.key_id:
        raise IndependentReproductionError("pinned evaluator key identity does not match the receipt")

    try:
        public_key = base64.b64decode(key.public_key_b64, validate=True)
        signature = base64.b64decode(receipt.signature_b64, validate=True)
        if len(public_key) != 32:
            raise IndependentReproductionError("pinned evaluator Ed25519 public key must be 32 bytes")
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, receipt_signing_message(receipt))
    except ImportError as exc:
        raise IndependentReproductionError("cryptography is required to verify evaluator signatures") from exc
    except (ValueError, TypeError) as exc:
        if isinstance(exc, IndependentReproductionError):
            raise
        raise IndependentReproductionError("evaluator key or signature encoding is invalid") from exc
    except InvalidSignature as exc:
        raise IndependentReproductionError("independent reproduction signature is invalid") from exc

    body = {
        "schema": "fb.independent-novelty-gate.v1",
        "candidate_hypothesis_id": candidate.hypothesis_id,
        "candidate_author_id": candidate.author_id,
        "candidate_algorithm_sha256": candidate.algorithm_sha256,
        "baseline_hypothesis_id": baseline.hypothesis_id,
        "baseline_author_id": baseline.author_id,
        "baseline_algorithm_sha256": baseline.algorithm_sha256,
        "baseline_protocol_sha256": baseline.protocol_sha256,
        "baseline_dataset_manifest_sha256": baseline.dataset_manifest_sha256,
        "baseline_environment_lock_sha256": baseline.environment_lock_sha256,
        "baseline_runner_sha256": baseline.runner_sha256,
        "baseline_result_sha256": baseline.result_sha256,
        "evaluator_id": receipt.evaluator_id,
        "key_id": receipt.key_id,
        "attested_at_utc": receipt.attested_at_utc,
        "receipt_signature_b64": receipt.signature_b64,
        "baseline_reproduction_verified": True,
        "novelty_status": "ELIGIBLE_FOR_HUMAN_REVIEW",
        "scientific_novelty_accepted": False,
        "limitations": [
            "The signature authenticates the attestation under the caller-pinned key; key governance is external.",
            "The gate verifies reproduction of the baseline, not validity or profitability of the candidate.",
            "A human reviewer must assess novelty, methodology and evidence before accepting a claim.",
        ],
    }
    body["report_sha256"] = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
    return body


__all__ = [
    "BaselineEvidence", "CandidateIdentity", "EvaluatorTrustRoot", "IndependentReproductionError",
    "IndependentReproductionReceipt", "receipt_body", "receipt_signing_message",
    "verify_independent_baseline",
]
