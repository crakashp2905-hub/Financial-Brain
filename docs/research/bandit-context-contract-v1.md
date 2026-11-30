# Financial contextual-bandit context contract

`BanditContext` freezes the decision timestamp, categorical regime, forecast
alpha and uncertainty, historical strategy-quality lower bound and effective
sample, spread and depth coverage, estimated round-trip cost and schedule,
portfolio exposure/cash/drawdown, and market-data health/missingness. Each of
the seven dimensions has a named evidence reference available by the decision
time. The context hash binds these inputs and evidence to one decision.

Numeric features are named and expose a stable order-independent mapping. The
regime remains categorical rather than being assigned a misleading ordinal
number. This schema does not choose or execute an arm and does not verify source
records; bandit policies still need to consume the same context, handle unsafe
data health, and persist the context hash with their decision receipts.
