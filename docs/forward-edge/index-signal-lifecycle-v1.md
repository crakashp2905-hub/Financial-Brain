# Index forecast to paper lifecycle

`reconcile_index_forecast_signal` verifies the immutable forecast journal row and reconciles
it against one forward paper session's decision, intent, OMS receipts, accounting inventory,
and current option quote. It persists each content-addressed reconciliation as
`index_signal_lifecycle` evidence in the session audit journal. Replaying the same evidence is
idempotent.

The state vocabulary is explicit:

| State | Meaning |
| --- | --- |
| `RESEARCH_ONLY` | The issue, source tier, or session is not prospective LIVE_PAPER evidence. |
| `NO_TRADE` | The forecast abstained/missed or the router recorded a non-trade decision. |
| `WATCH` | The issue exists but is not paper eligible. |
| `PAPER_ELIGIBLE` | The issued forecast passed eligibility, but has no routed decision. |
| `UNFILLED` | A route has no OMS intent/receipt or its receipt has zero filled quantity. |
| `OPEN` | Entry fills and inventory reconcile, with a fresh exitable bid mark. |
| `PARTIALLY_EXITED` | Exit receipts reduce, but do not close, the filled entry quantity; the remainder has a fresh mark. |
| `CLOSED` | Terminal close receipts account for the full entry filled quantity. |
| `UNPRICED` | Evidence conflicts, OMS is unresolved, inventory does not reconcile, or no sufficiently fresh executable bid can exit the remaining quantity. |

Only a two-sided executable quote with non-replay source, within the frozen quote-age bound,
and top bid depth at least as large as the remaining contract count can support `OPEN` or
`PARTIALLY_EXITED`. The record stores that bid and quote event hash, but does not estimate
unrealized P&L or count the bid/ask spread as profit. Exit quantities come from persisted
SELL receipts, not decisions or requested orders. A missing mark therefore yields
`UNPRICED`, never a zero-cost/zero-loss or ghost-profit result.

## Example

```python
result = reconcile_index_forecast_signal(
    runner,
    forecast_journal=forecast_journal,
    forecast_id=forecast_id,
    session_id=session_id,
    evaluated_at=clock.now(),
)
print(result.state, result.reason, result.evidence_sha256)
```

The session audit journal is the durable source for downstream dashboard projections. These
tests use controlled data and do not establish real-session coverage, independent clock
attestation, profitability, or live-trading readiness. The reconciliation conservatively marks
inventory as unpriced when instrument-level accounting cannot isolate the signal's remaining
quantity from other positions in the same contract.
