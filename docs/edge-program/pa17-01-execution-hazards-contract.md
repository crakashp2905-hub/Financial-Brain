# PA-17-01 execution-hazard acceptance contract

The paper execution fixtures must not choose favorable same-bar stop/target hindsight, fill at the stop price after a gap-through, invent liquidity for zero-volume or depthless books, close an option on stale/pre-trigger quotes, or fill while an exchange halt is active. Partial option liquidity remains queued until subsequent executable depth arrives.

Evidence: `tests/test_kernel_fills.py`; `tests/test_paper_options_exit.py`; `tests/test_forward_edge_session_runner.py`.
