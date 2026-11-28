# Broker isolation and physical-order transport boundary

The forward paper and intraday/replay entrypoints are separated from the legacy Kite order transport. The generated dependency graph checks the static import closure. Session modes deny physical orders, while hostile tests trap broker placement methods, request transport, and HTTP opener calls even when live flags are forged.

The current build policy keeps physical orders disabled. The paper runner may create simulated intents/fills, but this document does not enable or authorize broker order placement.

Evidence: `src/financial_brain/forward_edge/modes.py`; `scripts/forward_engine_graph.py`; `tests/test_source_inventory.py`; `tests/test_forward_edge_f00.py`; forged-flag tests in `tests/test_forward_edge_session_runner.py` and `tests/test_phase5_intraday_runner.py`.

Verification is repository-local and does not constitute a broker approval or account-level rehearsal.
