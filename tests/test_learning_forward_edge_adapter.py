from pathlib import Path

import pytest

from financial_brain.forward_edge.claim_tier import ClaimTier, TierEvidence
from financial_brain.learning.forward_edge_adapter import (
    ForwardEdgeAdapterError,
    ForwardEdgeClaim,
    ForwardEdgeLearningAdapter,
)

ROOT = Path(__file__).resolve().parents[1]
ADRS = ("ADR-0004", "ADR-0005", "ADR-0006")


def test_adapter_uses_canonical_local_paper_tier_without_granting_promotion_or_release():
    adapter = ForwardEdgeLearningAdapter(ROOT)
    claim = ForwardEdgeClaim("trial-1", ClaimTier.LOCAL_PAPER,
                             TierEvidence(local_paper_reconciled=True), ADRS)
    result = adapter.adapt(claim)
    assert result.tier == "LOCAL_PAPER"
    assert result.qualification == "LOCAL_PAPER"
    assert set(result.adr_sha256) == set(ADRS)
    assert len(result.claim_sha256) == 64
    assert result.promotion_allowed is False
    assert result.release_authorized is False


def test_adapter_delegates_independent_forward_session_floor_to_existing_claim_gate():
    adapter = ForwardEdgeLearningAdapter(ROOT)
    insufficient = ForwardEdgeClaim("trial-1", ClaimTier.INDEPENDENT_FORWARD,
                                    TierEvidence(independent_receipts_verified=True,
                                                 eligible_independent_sessions=59), ADRS)
    with pytest.raises(ForwardEdgeAdapterError, match="at least 60 eligible sessions"):
        adapter.adapt(insufficient)
    sufficient = ForwardEdgeClaim("trial-1", ClaimTier.INDEPENDENT_FORWARD,
                                  TierEvidence(independent_receipts_verified=True,
                                               eligible_independent_sessions=60), ADRS)
    assert adapter.adapt(sufficient).tier == "INDEPENDENT_FORWARD"


def test_adapter_rejects_claims_that_do_not_meet_existing_deployment_requirements():
    adapter = ForwardEdgeLearningAdapter(ROOT)
    claim = ForwardEdgeClaim("trial-1", ClaimTier.DEPLOYMENT_VALIDATED,
                             TierEvidence(deployment_broker_reconciled=True,
                                          compliance_verified=True,
                                          human_approval_recorded=False), ADRS)
    with pytest.raises(ForwardEdgeAdapterError, match="broker reconciliation, compliance and human approval"):
        adapter.adapt(claim)


def test_adapter_requires_explicit_known_adrs_and_existing_source_files():
    adapter = ForwardEdgeLearningAdapter(ROOT)
    evidence = TierEvidence(historical_replay=True)
    with pytest.raises(ForwardEdgeAdapterError, match="known, unique ADR"):
        adapter.adapt(ForwardEdgeClaim("trial-1", ClaimTier.HISTORICAL, evidence, ("ADR-9999",)))
    with pytest.raises(ForwardEdgeAdapterError, match="required ADR-0004"):
        ForwardEdgeLearningAdapter(ROOT / "missing").adapt(
            ForwardEdgeClaim("trial-1", ClaimTier.HISTORICAL, evidence, ("ADR-0004",)))
