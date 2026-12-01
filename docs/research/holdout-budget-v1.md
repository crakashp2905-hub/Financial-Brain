# Protected holdout budget v1

`HoldoutExposureLedger` requires a sealed predeclaration binding a dataset manifest, exact
period manifest, candidate-view count, per-candidate observation ceiling, total observation
budget, and expiry. The declaration and every authorized candidate view are sealed with an
externally supplied HMAC-SHA256 key and linked in a local SQLite chain. A candidate can view
the same protected period only once; requests beyond the declared counts fail closed. Reports
preserve each candidate/source hash, period and dataset identity, sample count, and ordinal.

Supply a random 32-byte or longer signing key from an external secret manager. The database
stores seals, not the key. Loss or rotation of that key prevents verification of the old chain;
there is no independent timestamp custody in this local implementation.

The new ledger is not yet integrated with `BaselineTrialLedger` or the protected backtest data
service. Its guarantees apply only to accesses routed through `authorize_view`; currently the
existing runner can still access data outside this ledger. It is an enforcement component for
future integration, not proof that historical holdout exposure was limited.
