"""Adapter from learning evidence to the repository's canonical forward-edge claim tiers.

This adapter can qualify a *claim label* only. It never grants promotion, release,
capital, or broker permission; existing forward-edge and ADR gates remain authoritative.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping

from financial_brain.forward_edge.claim_tier import ClaimTier, TierEvidence, qualify_claim

if TYPE_CHECKING:
    from financial_brain.agents.outcomes import ResearchOutcome


class ForwardEdgeAdapterError(ValueError):
    """Claim evidence could not be adapted to the canonical forward-edge tier contract."""


_ADR_PATHS = {
    "ADR-0004": Path("docs/adr/0004-one-evidence-standard.md"),
    "ADR-0005": Path("docs/adr/0005-broker-path-behind-stages.md"),
    "ADR-0006": Path("docs/adr/0006-small-allocation-tier.md"),
}


@dataclass(frozen=True, slots=True)
class ForwardEdgeClaim:
    trial_id: str
    tier: ClaimTier
    evidence: TierEvidence
    adr_ids: tuple[str, ...]
    outcome_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class AdaptedClaim:
    trial_id: str
    tier: str
    qualification: str
    claim_sha256: str
    adr_sha256: Mapping[str, str]
    tier_evidence: Mapping[str, bool | int] = field(default_factory=dict)
    outcome_sha256: str | None = None
    promotion_allowed: bool = False
    release_authorized: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "adr_sha256", MappingProxyType(dict(self.adr_sha256)))
        object.__setattr__(self, "tier_evidence", MappingProxyType(dict(self.tier_evidence)))

    def body(self) -> dict[str, object]:
        return {"trial_id": self.trial_id, "tier": self.tier, "qualification": self.qualification,
                "claim_sha256": self.claim_sha256, "adr_sha256": dict(self.adr_sha256),
                "tier_evidence": dict(self.tier_evidence), "outcome_sha256": self.outcome_sha256,
                "promotion_allowed": self.promotion_allowed,
                "release_authorized": self.release_authorized}


class ForwardEdgeLearningAdapter:
    """Use only the existing claim-tier qualification helper and preserve its strictness."""

    def __init__(self, repository_root: Path) -> None:
        self.repository_root = Path(repository_root).resolve()

    def adapt(self, claim: ForwardEdgeClaim) -> AdaptedClaim:
        if not isinstance(claim, ForwardEdgeClaim):
            raise ForwardEdgeAdapterError("typed ForwardEdgeClaim is required")
        if not isinstance(claim.trial_id, str) or not claim.trial_id.strip():
            raise ForwardEdgeAdapterError("trial_id is required")
        if not isinstance(claim.tier, ClaimTier) or not isinstance(claim.evidence, TierEvidence):
            raise ForwardEdgeAdapterError("canonical ClaimTier and TierEvidence are required")
        if (not isinstance(claim.adr_ids, tuple) or not claim.adr_ids
                or any(adr not in _ADR_PATHS for adr in claim.adr_ids)
                or len(set(claim.adr_ids)) != len(claim.adr_ids)):
            raise ForwardEdgeAdapterError("known, unique ADR references are required")
        if claim.outcome_sha256 is not None and (
                not isinstance(claim.outcome_sha256, str) or len(claim.outcome_sha256) != 64
                or any(char not in "0123456789abcdef" for char in claim.outcome_sha256)):
            raise ForwardEdgeAdapterError("outcome_sha256 must be a lowercase SHA-256")
        try:
            label = qualify_claim(claim.tier, claim.evidence)
        except ValueError as exc:
            raise ForwardEdgeAdapterError(str(exc)) from exc
        adr_hashes: dict[str, str] = {}
        for adr in claim.adr_ids:
            path = (self.repository_root / _ADR_PATHS[adr]).resolve()
            try:
                path.relative_to(self.repository_root)
                data = path.read_bytes()
            except (ValueError, OSError) as exc:
                raise ForwardEdgeAdapterError(f"required {adr} evidence is unavailable") from exc
            adr_hashes[adr] = hashlib.sha256(data).hexdigest()
        body = {"trial_id": claim.trial_id, "tier": label,
                "tier_evidence": asdict(claim.evidence), "adr_sha256": adr_hashes,
                "outcome_sha256": claim.outcome_sha256}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode("utf-8")).hexdigest()
        return AdaptedClaim(claim.trial_id, label, label, digest, adr_hashes,
                            asdict(claim.evidence), claim.outcome_sha256)

    def adapt_outcome(self, outcome: ResearchOutcome, *, tier_evidence: TierEvidence,
                      adr_ids: tuple[str, ...] = ("ADR-0004", "ADR-0005", "ADR-0006")) -> AdaptedClaim:
        """Bind a typed outcome to its matching canonical tier; never upgrades its evidence class."""
        from financial_brain.agents.outcomes import OutcomeEvidenceTier, ResearchOutcome

        if not isinstance(outcome, ResearchOutcome):
            raise ForwardEdgeAdapterError("typed ResearchOutcome is required")
        if not isinstance(tier_evidence, TierEvidence):
            raise ForwardEdgeAdapterError("canonical TierEvidence is required")
        expected = {
            OutcomeEvidenceTier.FIXTURE: ClaimTier.FIXTURE,
            OutcomeEvidenceTier.REPLAY: ClaimTier.HISTORICAL,
            OutcomeEvidenceTier.LOCAL_PAPER: ClaimTier.LOCAL_PAPER,
            OutcomeEvidenceTier.ATTESTED_FORWARD: ClaimTier.INDEPENDENT_FORWARD,
        }[outcome.evidence_tier]
        outcome_sha256 = str(outcome.machine_record()["record_sha256"])
        return self.adapt(ForwardEdgeClaim(
            trial_id=outcome.hypothesis_id, tier=expected, evidence=tier_evidence,
            adr_ids=adr_ids, outcome_sha256=outcome_sha256,
        ))
