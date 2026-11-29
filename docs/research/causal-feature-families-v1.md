# Causal feature family inventory v1

Checklist item: `SL-02-03` in `docs/edge-program/Financial_Brain_Unified_Master_Checklist_v3_0.md`.

The repo already has calculations for nine separate families. `financial_brain.features.build_causal_feature_families()` now exposes them through the canonical `FeatureDefinition` contract and binds each family's implementation file hashes, output fields, and existing leakage/behavior tests.

| Family | Existing outputs | Main implementation |
| --- | --- | --- |
| Price return | `ret_1d`, `ret_5d`, `ret_20d`, `ret_60d`, `ret_250d` | `features/indicators.py` |
| Volatility | `vol_20`, `vol_60`, `atr_14_pct` | `features/indicators.py`, `features/technical.py` |
| Range | `atr_14_pct`, `range_1h`, `stoch_k_14`, `williams_r_14` | `features/technical.py`, `features/intraday.py` |
| Trend | `mom_12_1`, `above_ma50`, `above_ma200`, `ma200_slope` | `features/indicators.py`, `regime/brain.py` |
| Volume participation | `rvol_30`, `adv20`, `obv_slope_20` | `features/intraday.py`, `features/indicators.py` |
| Gap | `gap` | `features/intraday.py` |
| Session VWAP | `vwap_dev` | `features/intraday.py` |
| Breadth | `breadth_200`, `advances`, `declines`, `above_open`, `above_vwap` | `regime/brain.py`, `regime/breadth.py`, `ingest/quote_archive.py` |
| Liquidity | `adv20`, observed spread/depth and Amihud proxy | `features/indicators.py`, `features/etf_liquidity.py` |

The catalog requires each family to name its market, horizon, formula, window, input schema hashes, event/availability fields, lag, output type and test references. It resolves referenced source files and test functions and records source hashes. A current historical feature-window test is not treated as proof of live point-in-time availability: the catalog explicitly marks minute availability and quote receipt timestamps as missing in the underlying legacy schemas.

This work standardizes the inventory and traces existing code; it does not rewrite or connect every family to the forward runner. In particular, exact provider arrival time, point-in-time universe membership, exchange entitlement coverage and parity between research SQL and live feature production remain open. SL-02-03 therefore remains `PARTIAL`.

Acceptance record: `docs/edge-program/SL-02-03-causal-feature-families-acceptance-2026-11-29.json`.
