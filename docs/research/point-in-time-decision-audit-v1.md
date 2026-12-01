# Point-in-time decision replay audit v1

`audit_point_in_time_decision` compares a frozen candidate recommendation with a
deterministic replay using the same strategy, model, parameters, risk policy,
input payload hashes, and decision timestamp. Every input carries its source,
payload, and availability time; future/unavailable data and duplicate IDs are
rejected before evaluation. The report records the original action, reason
codes and notional next to the replay result, and distinguishes an exact
reproduction from an identity/input mismatch or changed recommendation.

This provides the audit trail needed to explain why the same candidate would
or would not be recommended from the information available at that time. It is
not an independent receipt: the frozen receipt and evaluator identity are
caller supplied. Source custody, code deployment identity, and complete
historical data snapshots still need an independently anchored decision and
source pipeline. Replay results do not establish profitability or authorize
orders.
