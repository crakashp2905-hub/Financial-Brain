# Strategy interpreter v1

`strategy_interpreter.evaluate_strategy` evaluates the immutable typed nodes in
`research.strategy_grammar.StrategyGrammar`. The grammar is the program tree: there
is no source-code parser, Python `eval`/`exec`, dynamic import, network client, or
broker adapter in the evaluation path. The result is a deterministic paper-intent
proposal and a content hash; it never places an order.

Inputs are mappings from feature IDs to immutable tuples of finite numeric
`FeaturePoint` values. Every point carries a timezone-aware availability timestamp.
Inputs must already be ordered, and a point later than the decision timestamp
rejects the evaluation. Histories and intermediate result tuples are not mutated.

The interpreter implements `IDENTITY`, `LAG`, rolling rank, decile,
`PERCENT_CHANGE`, `ZSCORE`, `REALIZED_VOLATILITY`, relative strength,
sector/group neutralization, event age, and within-group cross-sectional rank.
Context-dependent operations require timestamp-aligned typed context; missing or
cyclic dependencies, mismatched benchmark clocks, missing group members, and
unavailable event clocks fail closed.
Context evaluation also requires a validated `StrategyAccessPlan`, which binds
explicit temporal references, joins, pivots and calendar-offset coverage before
the numerical transform runs.

Rolling rank is the midrank percentile of the latest value in its trailing window,
including the current bar; ties receive their average rank. Decile is the bounded
1–10 bucket derived from that percentile. Relative strength is the asset's
lookback return minus the benchmark's return over the same timestamp-aligned
period. Sector neutralization subtracts the same-group cross-sectional mean
(including the instrument); cross-sectional group returns the instrument's
midrank percentile within that group. Event age is elapsed bar intervals since
the latest event known at each source observation. Realized volatility is the
population standard deviation of log returns in the declared price window.

Hard limits are 10,000 points per input history, 64 transforms, 2,048 bars per
lookback, 65,536 estimated input/transform work cells, and a bounded feature input
map. Exceeding a limit raises `StrategyGrammarError`; it does not truncate data or
silently change a strategy. Trigger evaluation supports comparisons and threshold
crosses; output actions must be in the grammar's action mask.

This interpreter provides deterministic local evaluation, not a strategy
backtester, fill model, portfolio allocator, or profitability claim. Primitive
coverage, time-series versus cross-sectional semantics, and hostile-input checks
are recorded under SL-08-05.
