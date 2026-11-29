from __future__ import annotations

import base64
import hashlib
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.agents.independent_evaluation import (
    EvaluationTrustRoot,
    FixtureOnlyEvaluator,
    IndependentEvaluationError,
    SealedEvaluationContract,
    sealed_contract_sha256,
    verify_independent_evaluation,
)


def signed_evaluation():
    manifest = {"hypothesis_id": "candidate-2", "author_id": "research-agent-1",
                "evaluation_contract": {"split": "fixed"}}
    contract = SealedEvaluationContract(
        hypothesis_id="candidate-2", author_id="research-agent-1",
        contract_sha256=sealed_contract_sha256(manifest),
        sealed_at_utc="2026-11-29T07:00:00Z", candidate_manifest=manifest,
    )
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    evaluator_id, key_id = "reviewer-1", "key-1"
    receipt = FixtureOnlyEvaluator(
        {"contract_sha256": contract.contract_sha256,
         "metrics": {"net_return": -0.01, "drawdown": 0.04}, "outcome": "NO_EDGE_FOUND"},
        evaluator_id=evaluator_id, key_id=key_id, signing_key=private_key,
        attested_at_utc="2026-11-29T07:00:01Z",
    ).evaluate(contract)
    trust_roots = {(evaluator_id, key_id): EvaluationTrustRoot(
        evaluator_id, key_id, base64.b64encode(public_key).decode("ascii"),
    )}
    return contract, receipt, trust_roots


def test_signed_evaluator_receipt_is_bound_to_candidate_and_sealed_contract() -> None:
    contract, receipt, trust_roots = signed_evaluation()
    result = verify_independent_evaluation(
        contract=contract, receipt=receipt, trust_roots=trust_roots,
    )
    assert result["metrics"] == {"net_return": -0.01, "drawdown": 0.04}
    assert result["evaluator_id"] == "reviewer-1"
    assert result["contract_sha256"] == contract.contract_sha256
    assert result["evaluator_public_key_sha256"] == hashlib.sha256(
        base64.b64decode(trust_roots[("reviewer-1", "key-1")].public_key_b64)
    ).hexdigest()


def test_evaluator_must_differ_from_candidate_author_and_attest_after_seal() -> None:
    contract, receipt, trust_roots = signed_evaluation()
    with pytest.raises(IndependentEvaluationError, match="must differ from the candidate author"):
        verify_independent_evaluation(
            contract=contract,
            receipt=replace(receipt, evaluator_id=contract.author_id),
            trust_roots=trust_roots,
        )
    with pytest.raises(IndependentEvaluationError, match="predates the sealed contract"):
        verify_independent_evaluation(
            contract=contract,
            receipt=replace(receipt, attested_at_utc="2026-11-29T06:59:59Z"),
            trust_roots=trust_roots,
        )


def test_mutated_metrics_contract_and_signature_are_rejected() -> None:
    contract, receipt, trust_roots = signed_evaluation()
    with pytest.raises(IndependentEvaluationError, match="metrics do not match"):
        verify_independent_evaluation(
            contract=contract,
            receipt=replace(receipt, metrics={"net_return": 99.0}),
            trust_roots=trust_roots,
        )
    with pytest.raises(IndependentEvaluationError, match="does not match the sealed candidate contract"):
        verify_independent_evaluation(
            contract=contract,
            receipt=replace(receipt, contract_sha256="b" * 64),
            trust_roots=trust_roots,
        )
    with pytest.raises(IndependentEvaluationError, match="signature is invalid"):
        verify_independent_evaluation(
            contract=contract,
            receipt=replace(receipt, outcome="REJECTED"),
            trust_roots=trust_roots,
        )
    tampered_manifest = dict(contract.candidate_manifest)
    tampered_manifest["evaluation_contract"] = {"split": "unsealed"}
    with pytest.raises(IndependentEvaluationError, match="manifest does not match"):
        verify_independent_evaluation(
            contract=replace(contract, candidate_manifest=tampered_manifest),
            receipt=receipt,
            trust_roots=trust_roots,
        )
