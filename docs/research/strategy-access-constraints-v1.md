# Strategy access constraints v1

`research.strategy_constraints.StrategyAccessPlan` is the declarative access contract for strategy evaluation. The interpreter validates it before evaluating features.

- `TemporalReference` separates when a fact was observed from when it became usable. Either clock after the decision timestamp is rejected; availability cannot precede observation.
- `JoinDeclaration` requires explicit left and right keys, an allow-listed one-to-one or many-to-one cardinality, exact/as-of mode, a right-side availability time, and a maximum staleness. Future right-side rows, stale matches, duplicate join IDs, and mismatched exact clocks fail closed. Strategy-relative-strength joins require exact `source.available_at` to `benchmark.available_at`; cross-sectional joins require one-to-one as-of instrument identity.
- `PivotDeclaration` names row, column and value keys. Every source clock must be no later than the decision; non-unique cells require an explicit aggregation. The strategy cross-section adapter further requires unique instrument IDs, validates its declared keys, and binds declared source clocks to the actual rows.
- `CalendarOffset` bounds the offset size, requires a past/current anchor, and checks both decision-time eligibility and available coverage for the resolved target date.

The interpreter also independently checks raw feature availability, strictly increasing clocks, exact benchmark alignment, cross-sectional row clocks and event clocks per observation. Declarations do not override these data checks. The plan is immutable and bounded to 4,096 total declarations. A program that needs contextual market data must provide declarations matching the context; an undeclared implicit join or pivot is rejected.

Focused positive and hostile-input tests are in `tests/test_strategy_interpreter.py`. These checks prevent common lookahead paths in the represented input contract; they cannot prove that a provider truthfully reports source clocks or that upstream feature calculations did not conceal future data.
