# Learning to forward-edge claim adapter v1

`ForwardEdgeLearningAdapter` adapts a learning trial or typed `ResearchOutcome` to the canonical `ClaimTier` and `TierEvidence` types. It delegates qualification to `forward_edge.claim_tier.qualify_claim`; it does not copy or relax those tier rules. It requires explicit ADR-0004, ADR-0005 and ADR-0006 references and binds their current file hashes and the typed outcome digest into the claim digest. `FIXTURE` is a separate tier and requires explicit deterministic-fixture evidence; it is never relabeled as historical replay.

The result is only a qualified evidence label. It always sets `promotion_allowed=false` and `release_authorized=false`; promotion and broker/release authority remain with the existing forward-edge gates and accepted ADRs. The fixture-only research campaign now emits an adapted `FIXTURE` claim alongside each negative typed outcome. The durable archive revalidates the same canonical claim-tier gate and verifies the outcome/ADR-bound digest.

## Integration limitation

The adapter is not yet invoked automatically by the learning lifecycle, policy registry, or all report renderers. Callers can still emit learning lifecycle status without a tier label, but that status cannot authorize promotion or release. SL-03-14 remains PARTIAL until the adapters are wired into those outputs while the existing forward-edge promotion gates remain the sole authority.
