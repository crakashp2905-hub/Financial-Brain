# PA-04-09: protective stop quote clocks

The stop evaluator must distinguish when a quote was observed from when the
paper system could use it. A quote cannot trigger or fill a stop before its
availability time, and a quote older than the configured maximum age is not
executable evidence. The default maximum source age is 30 seconds.

`StopObservation.available_at` is optional for existing deterministic fixtures;
when omitted, the observation time remains the availability time. If supplied,
it must be timezone-aware and no earlier than `observed_at`. `evaluate_stop_path`
orders and times trigger/latency eligibility by availability time, while
retaining source observation time separately in `StopExecution`. Delayed stale
quotes are ignored, including for stop triggers.

Verification:

```powershell
python -m pytest tests/test_oms_stops.py tests/test_oms_oco.py -q --basetemp .pytest-pa0409-quote-time
python -m ruff check src/financial_brain/execution/oms/stops.py tests/test_oms_stops.py
python -m mypy src/financial_brain/execution/oms/stops.py --follow-imports=silent
```

The 18-test stop/OCO suite, Ruff, and scoped mypy pass. Runner lifecycle
integration, exchange-specific trigger rules, and prospective queue/slippage
calibration remain open; PA-04-09 is still PARTIAL.
