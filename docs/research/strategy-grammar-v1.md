# Typed strategy grammar v1

`financial_brain.research.strategy_grammar` represents a strategy proposal as immutable typed
data. It is not a Python-code generator or a strategy evaluator. A candidate declares:

- venue plus one or more asset classes or explicit instrument IDs;
- an event trigger with an allow-listed comparison, finite threshold, and bounded lookback;
- a finite tuple of allow-listed feature transforms with source, output ID, lookback, and named
  numeric parameters;
- a positive forecast horizon in bars;
- typed entry and exit rules, including a maximum holding period; and
- an explicit order-action mask containing the entry and exit actions.

The canonical representation is JSON with schema `fb.strategy_grammar.v1`. Its SHA-256 is stable
for the same typed specification. Unknown actions, transforms, operators, duplicate outputs,
unscoped instruments, non-finite parameters, and lookbacks outside the declared strategy bound are
rejected at construction time.

This schema only defines candidate shape. It does not assign an economic mechanism, assert that
the referenced feature exists or was available at the decision time, interpret the trigger, prove
market authorization, pass a risk gate, create an order, or establish a trading edge. Those checks
remain separate research, data, evaluation, and paper-execution gates.

Focused contract tests are in `tests/test_strategy_grammar.py`.
