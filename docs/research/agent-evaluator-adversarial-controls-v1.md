# Agent evaluator adversarial controls v1

The evaluator path for candidate paper results is
`python scripts/forward_session_daily_audit.py`. It reads frozen session state and the raw
append-only runner journal through SQLite read-only connections and uses only the Python
standard library. It does not call strategy or backtest code while checking evidence.

## Attacks checked

- **Lookahead:** every decision input must exist in the raw event log and have an
  availability timestamp no later than the decision timestamp. Decision manifests must
  point to the same event hashes and clocks. For marketable fills, the audit independently
  recomputes the earliest fill time from the decision time plus modeled latency and checks
  the frozen execution window.
- **Favorable fabricated fills:** for marketable-limit receipts, the audit reads the raw
  quote depth, binds it to the receipt's quote-event hash, replays tick rounding, adverse
  slippage, the limit and visible depth, and compares status, filled quantity, level fills,
  and average price. A receipt claiming a buy below executable asks or sell above executable
  bids cannot pass this check.
- **Re-chained tampering:** negative tests alter a decision to consume a future quote or
  alter a fill to a more favorable price, then recompute the entire local audit hash chain.
  The audit must still reject the evidence on semantic causality or execution grounds; a
  hash chain alone is not treated as proof of correctness.

Run the focused acceptance tests with:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -m pytest tests/test_forward_edge_session_runner.py::test_independent_daily_audit_verifies_raw_decision_and_quote_lineage tests/test_forward_edge_session_runner.py::test_independent_daily_audit_fails_closed_on_raw_log_tampering -q
```

The audit returns failure for invalid evidence, preventing it from being treated as a
clean paper-evaluation cohort. `--reference-journal-db` can additionally compare the
entire raw record stream against a separate reference journal.

## Limits

The audit verifies consistency against the raw data supplied to it. It does not
cryptographically authenticate the exchange/provider source or establish entitlement;
an event's `evidence_id` is not a source signature. An attacker who can replace both the
raw log and its purported reference can rewrite history. Marketable fills are recomputed
from the captured book, while passive fills retain separate queue-position limits. The
report does not calculate Sharpe; it makes invalid decision/fill evidence fail the
evidence gate before a performance claim can be accepted.
