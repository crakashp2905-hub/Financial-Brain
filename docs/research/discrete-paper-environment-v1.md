# Discrete cash-equity paper environment v1

`DiscretePaperEnvironment` provides a deterministic one-instrument, long-only,
fixed-lot environment for sequential research. Its finite action vocabulary is
`HOLD`, `ENTER`, `REDUCE`, `EXIT`, and `CASH`. The environment publishes the
currently feasible subset before each decision. Entry can add exactly one
configured lot subject to cash, maximum-position-fraction, and maximum-quantity
limits. Reduce sells one lot only when more than one lot is held; exit closes
all shares; cash is an explicit flat-state action. Unsupported requested actions
are rejected.

Quotes must be quote-backed, non-crossed, source identified, hash bound, and
fresh at the decision timestamp. Exchange, receipt, availability, and decision
clocks are validated. Inventory, cash, mark-to-mid equity, execution price,
commission/tax, spread/slippage shortfall, gross P&L, net P&L, and net reward
are tracked separately. Every step emits a deterministic receipt hash.

This is a paper/research state machine only; it has no broker/order adapter,
multi-asset portfolio accounting, partial-fill queue model, or live execution
authority. Integration with the shared forward-session runner and prospective
market feed remains outstanding, so SL-12-02 stays PARTIAL.
