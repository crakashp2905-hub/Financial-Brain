# Learning to forward-edge claim adapter v1

`ForwardEdgeLearningAdapter` adapts a learning trial to the existing `ClaimTier` and `TierEvidence` types. It delegates qualification to `forward_edge.claim_tier.qualify_claim`; it does not copy or relax those tier rules. It requires explicit ADR-0004, ADR-0005 and ADR-0006 references and binds their current file hashes into the claim digest.

The result is only a qualified evidence label. It always sets `promotion_allowed=false` and `release_authorized=false`; promotion and broker/release authority remain with the existing forward-edge gates and accepted ADRs.

## Integration limitation

The adapter is not yet invoked automatically by the learning lifecycle, policy registry, or all report renderers. Callers can still emit learning lifecycle status without a tier label, but that status cannot authorize promotion or release. SL-03-14 remains PARTIAL until the adapters are wired into those outputs while the existing forward-edge promotion gates remain the sole authority.
