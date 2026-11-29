# Streaming OHLCV aggregation v1

Checklist link: `SL-02-02` in `docs/edge-program/Financial_Brain_Unified_Master_Checklist_v3_0.md`.

`features.streaming_bars.StreamingOHLCVAggregator` consumes normalized one-minute OHLCV for a
frozen instrument universe and an explicit exchange session. It builds 1m, 5m, 15m, 30m, 1h, and
session-day bars, with intervals anchored to session open rather than midnight. Each bar includes
expected/observed minute counts, exact missing-minute timestamps, source event identities and
payload hashes, latest source availability and the watermark at which it finalized. Bar hashes are
deterministic and commit to the contributing source-minute payloads.

The caller advances a monotonic event-time watermark after its configured late-data allowance.
Only intervals ending by that watermark finalize. Observations unavailable by the finalization
clock are excluded. Missing prices and volume are never filled; a zero-observation bar has null OHLC
and zero observed volume. Late events and conflicting duplicates are rejected after finalization.

An exchange session can end inside a nominal 30m or 1h window. The final bar reports both nominal
and actual duration and sets `session_stub`; consumers can use the complete available session stub
without mistaking a 15-minute terminal interval for a full hour. `complete` means every minute
expected inside the actual exchange session interval was observed by finalization.

The item is **COMPLETE** for its stated aggregation contract. It does not fetch data: Kite/provider
normalization, actual paper-runner wiring, source permissions, data-correction invalidation, and
streaming/offline parity remain distinct tasks.

Verification: `tests/test_streaming_bars.py` (7 passed), Ruff, and mypy. The hashed acceptance
record is `docs/edge-program/SL-02-02-streaming-ohlcv-acceptance-2026-11-29.json`.
