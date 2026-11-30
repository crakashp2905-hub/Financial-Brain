# Typed strategy grammar v1

`financial_brain.research.strategy_grammar` represents a strategy proposal as immutable typed
data. It is not a Python-code generator or a strategy evaluator. A candidate declares:

- venue plus one or more asset classes or explicit instrument IDs;
- an event trigger with an allow-listed comparison, finite threshold, and bounded lookback;
- a finite tuple of allow-listed feature transforms with source, output ID, lookback, named
  numeric parameters, and a link to an economic hypothesis;
- one or more hypotheses classified as risk premium, liquidity, behavioral delay, structural
  demand, event timing, or market microstructure;
- a positive forecast horizon in bars;
- typed entry and exit rules, including a maximum holding period; and
- an explicit order-action mask containing the entry and exit actions.

The candidate selects a primary hypothesis whose horizon must match its forecast horizon. Every
transformed feature references a declared hypothesis. Each hypothesis must include a mechanism
statement, predicted direction, horizon, failure regime, and falsifying test before the grammar
accepts the candidate.

The canonical representation is JSON with schema `fb.strategy_grammar.v1`. Its SHA-256 is stable
for the same typed specification. Unknown actions, transforms, operators, duplicate outputs or
hypotheses, unscoped instruments, non-finite parameters, missing mechanism/falsification fields,
and lookbacks outside the declared strategy bound are rejected at construction time.

This schema only defines candidate shape and requires a falsifiable rationale. It does not prove
that the proposed economic mechanism is true, that the referenced feature exists or was available
at the decision time, interpret the trigger, prove market authorization, pass a risk gate, create
an order, or establish a trading edge. Those checks remain separate research, data, evaluation,
and paper-execution gates.

The interpreter's supported primitive contract and required timestamp-aligned context are
documented in [strategy-interpreter-v1.md](strategy-interpreter-v1.md). The allow-listed enum is
broader than a grammar-only schema: constructing a candidate does not imply every primitive has
been supplied with the context required to execute it.

Focused contract tests are in `tests/test_strategy_grammar.py`.
