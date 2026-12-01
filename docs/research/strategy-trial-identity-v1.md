# Strategy trial identity v1

`research.strategy_identity.semantic_strategy_sha256` is the stable identity to use for trial de-duplication. It is distinct from `StrategyGrammar.sha256()`: the latter hashes the submitted, versioned syntax; the semantic hash identifies represented behavior.

The semantic identity includes exact instrument/venue and raw feature identifiers, allowed actions, lookback and forecast horizon, each referenced trigger's operator/threshold/window, entry and exit behavior, and a structural hash of each reachable transform node. It sorts set-like scope/action/parameter fields, normalizes numeric `-0.0` and integer/float representations, ignores strategy labels/version and local output/hypothesis IDs, removes unused transform declarations, inlines parameter-free identity transforms, and folds consecutive parameter-free lag operations by adding their lookbacks. Transform dependencies are hashed recursively, so declaration order does not affect identity. Raw IDs are preserved exactly because the repository has no alias registry proving that whitespace, case or Unicode variants refer to the same data.

Economic rationale is recorded separately from behavioral identity. Changing the prose or category of a hypothesis does not mint a new trial identity for an otherwise identical strategy; candidate registration should retain both the semantic strategy hash and its hypothesis/evidence record. Raw feature names remain part of identity because no alias registry proves that two differently named raw features have identical data semantics.

This canonicalizer covers the current unary-transform grammar. It does not prove that two different raw data sources are equivalent, canonicalize arbitrary Python/SQL expressions, or apply unimplemented rewrite rules to future binary operators. New grammar operators require explicit canonicalization rules and equivalence tests before they are admitted.

Tests cover alias/order/rationale normalization, dead declarations, behavioral changes, lag algebra and cycle rejection in `tests/test_strategy_identity.py`.
