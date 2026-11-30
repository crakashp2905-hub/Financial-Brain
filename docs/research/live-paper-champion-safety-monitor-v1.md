# Live paper champion financial safety monitor v1

The Kite read-only intraday paper runner can connect to an initialized `ChampionGovernanceStore` with `--champion-governance-db`. It verifies the governance hash chain before requesting quotes. A persisted `SAFE_HOLD` or entries-disabled state blocks new engine entries at startup.

When the paper engine reaches its signed operational plan's daily net-loss or peak-to-valley drawdown limit, it latches entries off, hashes the realized net P&L, marked open positions and estimated exit costs, and stages an automatic champion rollback. The rollback evidence digest binds that engine snapshot hash to the accepted Kite `PAPER_SIMULATION` data-permission digest. The governance journal records `DAILY_LOSS_LIMIT` or `DRAWDOWN_LIMIT`, demotes to the frozen safe model, and enters `SAFE_HOLD`. Position management continues so existing simulated positions can still exit.

After the configured number of consecutive Kite quote failures, the runner also latches entries off and records an `OUTAGE` rollback with a digest over the session plan, failure class/count, feed-health snapshot, and data-permission digest. The same frozen evidence digest is reused on retries, making governance writes idempotent. A recovered quote feed does not re-enable entries; the champion stays in `SAFE_HOLD` until a separately approved change.

The integration tests exercise an approved paper champion through the actual Kite live-paper runner, drive it through both a stop-loss breach and a repeated quote outage, and verify the durable SAFE_HOLD events and matching evidence digests. Separate tests prove an uninitialized store blocks before any quote request and operational transitions are idempotent. Current focused verification: 61 tests passed across intraday paper, runner, champion governance, and monitor suites; Ruff passed for all touched source/test files; targeted mypy passed for the governance store, runner, and engine.

## Provision and run

Prepare an owner-reviewed `fb.champion-safe-policy.v1` JSON file with these exact fields:

```json
{
  "schema": "fb.champion-safe-policy.v1",
  "strategy_id": "safe-paper-policy",
  "model_sha256": "<lowercase sha256>",
  "max_risk_fraction": 0.01,
  "capital_fraction": 0.1,
  "live_release_sha256": "<lowercase sha256>"
}
```

Initialize the immutable safe state and inspect it:

```text
fb champion-governance init --db data/champion-governance.sqlite --safe-policy-file safe-policy.json
fb champion-governance status --db data/champion-governance.sqlite
```

For live paper quotes, supply the existing data-permission file and signed paper operational plan and approval inputs, plus `--champion-governance-db data/champion-governance.sqlite`.

## Fail-safe behavior and limits

If governance cannot be verified, the runner blocks before requesting quotes. If the safety rollback write fails after a loss latch, the paper engine keeps new entries disabled, records `ROLLBACK_WRITE_FAILED`, retries the same evidence-bound transition on later polls, and continues monitoring existing exits. The governance transition ID makes successful retry idempotent.

Without `--champion-governance-db`, the intraday engine's local loss latch still blocks new entries, but it cannot demote the persisted champion. This runner remains paper-only and sends no broker orders. The snapshot is integrity-hashed and bound to the permission record; this implementation does not obtain independent timestamp custody or cryptographically attest each Kite quote. Restart recovery of `DayEngine` open-trade state remains a separate reliability requirement.

This monitor connects financial daily-loss/drawdown gates and repeated quote outages. Accounting mismatches, order-state uncertainty, feed staleness without request exceptions, strategy drift, and manual pause still need equivalent production event wiring before the broader automatic-demotion checklist item can be marked complete.
