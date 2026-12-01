# Forward index-option position monitor

The index forecast adapter creates frozen option exit policies on the opening decision. The
policy binds the contract, quantity and lot size, expiry, time exit, quote freshness limit,
optional bid stop/target, and a canonical SHA-256. The policy is immutable with the decision.

## Event-loop wiring

Use a separate completed-bar callback for the forecast cadence and pass this monitor as the
forward runner's `evaluate_protective_exits` callback:

```python
from financial_brain.forward_edge.index_option_monitor import (
    index_option_protective_exit_handler,
)

runner.run_event_loop(
    session_id=session_id,
    config=config,
    events=events,
    session_open_at=session_open_at,
    preflight=preflight,
    consumer_id="index-options-v1",
    on_market_event=on_market_event,
    on_completed_bar=on_15m_forecast_bar,
    evaluate_protective_exits=index_option_protective_exit_handler(session_id=session_id),
    venue_calendar=calendar,
    venue="NFO",
)
```

The event loop invokes the protective-exit handler for every event, independent of the
completed-bar forecast cadence. The monitor ignores unrelated contracts, rejects fixture,
replay, synthetic, backtest, future, stale, missing, non-executable, and post-expiry marks,
and persists an idempotent evaluation sample and component heartbeat. Missing or stale marks
create unresolved exposure evidence. Only a fresh observed executable bid can price an exit.

When an evaluation is `EXIT`, an orchestrator must create a matching manifest and an explicit
runner risk verdict, then call `execute_index_option_exit`. That function journals the frozen
`CLOSE_POSITION` decision and routes a SELL paper intent through the existing forward OMS,
including order latency, price limits, fill, cost, accounting, and durable outbox checks. A
denied verdict remains recorded and creates no order. An unreceipted or nonterminal exit
intent suppresses another exit for that position until OMS reconciliation establishes the
remaining quantity.

## Evidence and limitations

The tests verify stop, target, time and expiry triggers, evidence-backed invalidation,
unpriced quote conditions, unresolved exposure and resolution, forecast/monitor cadence
separation, risk-gated paper close, remaining-position reconstruction, expiry-day close
behavior, and suppression during OMS ambiguity. Fixture tests do not establish observed
market performance. A live/paper operator must provide the versioned contract universe,
data rights, source timestamps, decision manifest, risk verdict, and paper-execution controls.
Independent clock attestation and prospective performance validation remain external evidence
requirements. Multiple independently opened positions in the same option contract should not
be enabled until close-fill attribution is position-specific rather than instrument-aggregate.
