# Offline broker order dry-run v1

`forward_edge.broker_dry_run.BrokerDryRunLedger` performs an offline order
preflight. It checks a frozen eligible-instrument set, cumulative portfolio
exposure limits, point-in-time margin evidence with an expiry, and an exact
scope human approval stored in `ApprovalReceiptStore` under deployment-pinned
Ed25519 public keys.

The approval scope hashes the complete proposed order, eligible universe,
current positions, sector classifications, portfolio limits, and margin
evidence. The durable local ledger makes the idempotency key single-use: the
same key and scope replay the original report; the same key with changed
inputs is rejected. Results are immutable in SQLite and have a verifiable
digest. Every report records its evaluation time and, when present, the
approving actor, approval interval, and signature digest.

This module has no broker client, network transport, or order-submission
parameter. Reports always set `broker_orders=false` and `network_access=false`.
The margin record is supplied by the caller and its source hash/time window are
checked; this verifier does not independently authenticate the margin provider
or claim a broker-confirmed account balance. It is an engineering preflight,
not a broker rehearsal or authorization to trade.
