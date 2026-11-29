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

The current interpreter implements `IDENTITY`, `LAG`, `PERCENT_CHANGE`, `ZSCORE`,
and `REALIZED_VOLATILITY`. It rejects rolling-rank, relative-strength,
sector-neutralization, and event-age primitives until their required
cross-sectional/event context is represented by a typed input contract. A missing
or cyclic transform dependency also fails closed.

Hard limits are 10,000 points per input history, 64 transforms, 2,048 bars per
lookback, 65,536 estimated input/transform work cells, and a bounded feature input
map. Exceeding a limit raises `StrategyGrammarError`; it does not truncate data or
silently change a strategy. Trigger evaluation supports comparisons and threshold
crosses; output actions must be in the grammar's action mask.

This interpreter provides deterministic local evaluation, not a strategy
backtester, fill model, portfolio allocator, or profitability claim. Its supported
primitive surface is intentionally smaller than the grammar enum; the remaining
primitives are tracked separately under SL-08-05.
