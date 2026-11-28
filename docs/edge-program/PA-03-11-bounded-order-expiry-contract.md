# PA-03-11 bounded paper-order expiry contract

Every `ForwardSessionRunner.execute_paper_intent` request now has a finite
execution window. A caller may set `max_wait_ms` on the order; otherwise the
runner uses the frozen session constraint `max_order_wait_ms`. If neither is
available, submission fails before an intent or reservation is written. An
order timeout above the frozen maximum is also rejected before mutation.

The persisted intent records `as_of`, `first_executable_after`, `expires_at`,
last-good-quote age, and execution method. Orders without execution intents
continue to show absent execution timing in the session telemetry.

Acceptance command:

```powershell
python -m pytest --basetemp .pytest-pa0311-bounded-expiry tests/test_forward_edge_session_runner.py tests/test_forward_edge_strategy_pipeline.py tests/test_forward_edge_intent_timing.py -q
```

The test suite also proves an order cannot fill after its expiry merely because
its quote arrived before the deadline; the terminal result is `MISSED` with
zero filled quantity.

Result: 134 passed. Ruff and targeted mypy passed.

PA-03-11 remains partial until equivalent bounded expiry and timing tags are
enforced across the legacy intraday, options, mutual-fund, and other paper
decision paths.
