# Forward-edge decision gates, capability rendering, and trial charter

## F17: instrument and market-data gates

Before a paper decision executes, the forward pipeline evaluates instrument rules and observed market data. It emits stable instrument reject codes for invalid status, expiry, lot, freeze, tick/price, and session phase. Market-data evaluation checks observation age, bid/ask/spread, volume, circuit limits, freeze quantity, session/auction conditions, source identity, and scoped data permission. Missing or invalid gate inputs fail closed.

Evidence: `src/financial_brain/forward_edge/pipeline.py`; `src/financial_brain/forward_edge/data_gate.py` and `src/financial_brain/forward_edge/data_permissions.py`; `tests/test_forward_edge_integrity_gates.py`.

## F13: tracker-derived capability matrix

The capability matrix is rendered from the tracker rather than maintained as an independent hand-written status. `scripts/forward_edge_capability_matrix.py --check` compares the committed matrix with the current tracker output; tracker tests cover rendering and capabilities.

Evidence: `src/financial_brain/forward_edge/tracker.py`; `scripts/forward_edge_capability_matrix.py`; `docs/forward-edge/capability-matrix.json`; `tests/test_forward_edge_tracker.py`.

## F00: frozen experiment charter and cohort

New protected trials require an exact frozen charter and non-empty cohort schedule. The schedule hash must bind to the charter; windows must be valid and contained by charter dates; trial identity/date must match; admission must fall inside a cohort; approval scope binds the exact charter and schedule. Protected trial records cannot silently change their preregistered scope.

Evidence: `src/financial_brain/forward_edge/trials.py`; `tests/test_forward_edge_f00.py`; `tests/test_forward_edge_pipeline_compat.py`.

## Limitations

These gates establish tested software behavior and generated-matrix freshness, not complete exchange/security-master facts, data-provider rights, or prospective trading performance.

