"""Signed result envelopes for a sealed-contract independent evaluator boundary.

The campaign can hand an evaluator a contract before it requests result metrics. A
signature authenticates the returned envelope under caller-pinned trust roots; it does
not establish that the key is organizationally independent or that the evaluator ran in
an isolated process.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SIGNING_PREFIX = b"FB-INDEPENDENT-EVALUATION-V1\n"
_OUTCOMES = frozenset({"NO_EDGE_FOUND", "REJECTED", "REVIEW_REQUESTED"})


class IndependentEvaluationError(ValueError):
    """A sealed contract or independent evaluator result failed verification."""


@dataclass(frozen=True)
class SealedEvaluationContract:
    hypothesis_id: str
    author_id: str
    contract_sha256: str
    sealed_at_utc: str
    candidate_manifest: dict[str, Any]


@dataclass(frozen=True)
class IndependentEvaluationReceipt:
    hypothesis_id: str
    author_id: str
    contract_sha256: str
    metrics_sha256: str
    outcome: str
    evaluator_id: str
    key_id: str
    sealed_at_utc: str
    attested_at_utc: str
    signature_b64: str
    metrics: dict[str, int | float]


@dataclass(frozen=True)
class EvaluationTrustRoot:
    evaluator_id: str
    key_id: str
    public_key_b64: str


class IndependentEvaluator(Protocol):
    """Evaluator receives only the sealed contract and owns its own outcome data."""

    def evaluate(self, contract: SealedEvaluationContract) -> IndependentEvaluationReceipt:
        """Evaluate a sealed contract and return a signed, contract-bound receipt."""


class FixtureOnlyEvaluator:
    """In-process fixture adapter for tests and demos; its key is not an identity root."""

    def __init__(self, fixture: Mapping[str, Any], *, evaluator_id: str, key_id: str,
                 signing_key: Any, attested_at_utc: str) -> None:
        self._fixture = dict(fixture)
        self.evaluator_id = evaluator_id
        self.key_id = key_id
        self._signing_key = signing_key
        self.attested_at_utc = attested_at_utc

    def evaluate(self, contract: SealedEvaluationContract) -> IndependentEvaluationReceipt:
        """Read fixture outcomes only after receiving a recorded sealed contract."""
        if self._fixture.get("contract_sha256") != contract.contract_sha256:
            raise IndependentEvaluationError("fixture does not match the sealed evaluation contract")
        metrics = self._fixture.get("metrics")
        if not isinstance(metrics, Mapping):
            raise IndependentEvaluationError("fixture metrics must be an object")
        digest = metrics_sha256(metrics)
        outcome = self._fixture.get("outcome", "REJECTED")
        receipt = IndependentEvaluationReceipt(
            hypothesis_id=contract.hypothesis_id,
            author_id=contract.author_id,
            contract_sha256=contract.contract_sha256,
            metrics_sha256=digest,
            outcome=str(outcome),
            evaluator_id=self.evaluator_id,
            key_id=self.key_id,
            sealed_at_utc=contract.sealed_at_utc,
            attested_at_utc=self.attested_at_utc,
            signature_b64="",
            metrics=dict(metrics),
        )
        signature = self._signing_key.sign(receipt_signing_message(receipt))
        return IndependentEvaluationReceipt(
            **{**receipt.__dict__, "signature_b64": base64.b64encode(signature).decode("ascii")}
        )


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise IndependentEvaluationError("evaluation evidence must be finite JSON") from exc


def sealed_contract_sha256(candidate_manifest: Mapping[str, Any]) -> str:
    """Hash the complete candidate/test contract handed to the independent evaluator."""
    if not isinstance(candidate_manifest, Mapping) or not candidate_manifest:
        raise IndependentEvaluationError("sealed candidate manifest must be a non-empty object")
    body = {"schema": "fb.sealed-candidate-evaluation-contract.v1",
            "candidate_manifest": dict(candidate_manifest)}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def metrics_sha256(metrics: Mapping[str, int | float]) -> str:
    if not isinstance(metrics, Mapping) or not metrics:
        raise IndependentEvaluationError("independent evaluator metrics must be a non-empty object")
    for name, value in metrics.items():
        if (not isinstance(name, str) or not name.strip() or isinstance(value, bool)
                or not isinstance(value, (int, float))):
            raise IndependentEvaluationError("evaluator metrics must have string names and numeric values")
    return hashlib.sha256(_canonical(dict(metrics)).encode("utf-8")).hexdigest()


def receipt_body(receipt: IndependentEvaluationReceipt) -> dict[str, str]:
    """Return fields covered by an evaluator signature; metrics are bound by digest."""
    return {
        "schema": "fb.independent-evaluation-receipt.v1",
        "hypothesis_id": receipt.hypothesis_id,
        "author_id": receipt.author_id,
        "contract_sha256": receipt.contract_sha256,
        "metrics_sha256": receipt.metrics_sha256,
        "outcome": receipt.outcome,
        "evaluator_id": receipt.evaluator_id,
        "key_id": receipt.key_id,
        "sealed_at_utc": receipt.sealed_at_utc,
        "attested_at_utc": receipt.attested_at_utc,
    }


def receipt_signing_message(receipt: IndependentEvaluationReceipt) -> bytes:
    return _SIGNING_PREFIX + _canonical(receipt_body(receipt)).encode("utf-8")


def _parse_utc(value: str, label: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise IndependentEvaluationError(f"{label} must be an explicit UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise IndependentEvaluationError(f"{label} must be valid ISO-8601") from exc
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise IndependentEvaluationError(f"{label} must use UTC")
    return parsed


def verify_independent_evaluation(
    *,
    contract: SealedEvaluationContract,
    receipt: IndependentEvaluationReceipt,
    trust_roots: Mapping[tuple[str, str], EvaluationTrustRoot],
) -> dict[str, Any]:
    """Verify evaluator separation, sealed-contract binding, timing and Ed25519 receipt."""
    for value, label in (
        (contract.hypothesis_id, "contract hypothesis_id"), (contract.author_id, "contract author_id"),
        (receipt.hypothesis_id, "receipt hypothesis_id"), (receipt.author_id, "receipt author_id"),
        (receipt.evaluator_id, "receipt evaluator_id"), (receipt.key_id, "receipt key_id"),
    ):
        if not isinstance(value, str) or not value.strip():
            raise IndependentEvaluationError(f"{label} is required")
    for value, label in (
        (contract.contract_sha256, "sealed contract digest"),
        (receipt.contract_sha256, "receipt contract digest"),
        (receipt.metrics_sha256, "receipt metrics digest"),
    ):
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise IndependentEvaluationError(f"{label} must be lowercase SHA-256")
    if (receipt.hypothesis_id, receipt.author_id, receipt.contract_sha256) != (
        contract.hypothesis_id, contract.author_id, contract.contract_sha256,
    ):
        raise IndependentEvaluationError("evaluator receipt does not match the sealed candidate contract")
    if (contract.candidate_manifest.get("hypothesis_id") != contract.hypothesis_id
            or contract.candidate_manifest.get("author_id") != contract.author_id
            or sealed_contract_sha256(contract.candidate_manifest) != contract.contract_sha256):
        raise IndependentEvaluationError("sealed candidate manifest does not match its contract digest")
    if receipt.evaluator_id == contract.author_id:
        raise IndependentEvaluationError("independent evaluator must differ from the candidate author")
    sealed_at = _parse_utc(contract.sealed_at_utc, "contract sealed_at_utc")
    if receipt.sealed_at_utc != contract.sealed_at_utc:
        raise IndependentEvaluationError("receipt is bound to a different contract seal time")
    attested_at = _parse_utc(receipt.attested_at_utc, "receipt attested_at_utc")
    if attested_at < sealed_at:
        raise IndependentEvaluationError("evaluator attestation predates the sealed contract")
    if receipt.outcome not in _OUTCOMES:
        raise IndependentEvaluationError("independent evaluator outcome is not a terminal research state")
    if metrics_sha256(receipt.metrics) != receipt.metrics_sha256:
        raise IndependentEvaluationError("evaluator metrics do not match the signed metrics digest")
    try:
        root = trust_roots[(receipt.evaluator_id, receipt.key_id)]
    except (KeyError, TypeError) as exc:
        raise IndependentEvaluationError("evaluator key is absent from the pinned trust roots") from exc
    if root.evaluator_id != receipt.evaluator_id or root.key_id != receipt.key_id:
        raise IndependentEvaluationError("pinned evaluator trust-root identity does not match the receipt")
    try:
        public_key = base64.b64decode(root.public_key_b64, validate=True)
        signature = base64.b64decode(receipt.signature_b64, validate=True)
        if len(public_key) != 32:
            raise IndependentEvaluationError("Ed25519 trust-root key must be 32 bytes")
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, receipt_signing_message(receipt))
    except ImportError as exc:
        raise IndependentEvaluationError("cryptography is required to verify evaluator receipts") from exc
    except (ValueError, TypeError) as exc:
        if isinstance(exc, IndependentEvaluationError):
            raise
        raise IndependentEvaluationError("evaluator public key or signature encoding is invalid") from exc
    except InvalidSignature as exc:
        raise IndependentEvaluationError("independent evaluator signature is invalid") from exc
    return {
        "schema": "fb.verified-independent-evaluation.v1",
        "hypothesis_id": contract.hypothesis_id,
        "contract_sha256": contract.contract_sha256,
        "metrics_sha256": receipt.metrics_sha256,
        "metrics": dict(receipt.metrics),
        "outcome": receipt.outcome,
        "evaluator_id": receipt.evaluator_id,
        "key_id": receipt.key_id,
        "evaluator_public_key_sha256": hashlib.sha256(public_key).hexdigest(),
        "sealed_at_utc": receipt.sealed_at_utc,
        "attested_at_utc": receipt.attested_at_utc,
        "signature_b64": receipt.signature_b64,
    }


__all__ = [
    "EvaluationTrustRoot", "IndependentEvaluationError", "IndependentEvaluationReceipt",
    "IndependentEvaluator", "SealedEvaluationContract", "metrics_sha256", "receipt_body",
    "receipt_signing_message", "sealed_contract_sha256", "verify_independent_evaluation",
]
