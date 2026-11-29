"""Versioned inventory of causal feature families already implemented in the repo.

The inventory links each calculation to its code, output fields, tests, input schema
contract and known point-in-time gaps. It does not upgrade a family to live-safe merely
because its historical formula uses backward-looking windows.
"""
from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path

from .definition import FeatureDefinition, FeatureInput, FeatureRegistry


@dataclass(frozen=True, slots=True)
class CausalFeatureFamily:
    family_id: str
    definition: FeatureDefinition
    implementation_refs: tuple[str, ...]
    output_fields: tuple[str, ...]
    test_refs: tuple[str, ...]
    point_in_time_status: str
    gaps: tuple[str, ...]
    implementation_sha256: tuple[tuple[str, str], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "family_id": self.family_id,
            "definition": self.definition.as_dict(),
            "implementation_refs": list(self.implementation_refs),
            "implementation_sha256": dict(self.implementation_sha256),
            "output_fields": list(self.output_fields),
            "test_refs": list(self.test_refs),
            "point_in_time_status": self.point_in_time_status,
            "gaps": list(self.gaps),
        }


_PRICE_SCHEMA = "adjusted_prices(v1,lineage,business_date,close_adj); eod_prices(observed_at)"
_MINUTE_SCHEMA = "minute_bars(v1,instrument_token,ts,open,high,low,close,volume)"
_QUOTE_SCHEMA = "quote_archive.quotes(v1,ts,symbol,ltp,vwap,volume,bid,ask,depth_bid_qty,depth_ask_qty)"
_BREADTH_SCHEMA = "features(v1,lineage,business_date,above_ma200,ret_20d,adv20)"


def _schema_hash(contract: str) -> str:
    return hashlib.sha256(contract.encode("utf-8")).hexdigest()


def build_causal_feature_families(root: Path | None = None) -> tuple[CausalFeatureFamily, ...]:
    """Return the nine distinct requested families, bound to current source content."""
    repo = (root or Path(__file__).resolve().parents[3]).resolve()
    adjusted = FeatureInput("adjusted_ohlcv", "financial_brain.adjusted_prices",
                            _schema_hash(_PRICE_SCHEMA), "business_date", "eod_prices.observed_at")
    minutes = FeatureInput("minute_ohlcv", "financial_brain.minute_bars",
                           _schema_hash(_MINUTE_SCHEMA), "ts", "availability_timestamp_missing")
    quotes = FeatureInput("archived_quotes", "financial_brain.quote_archive.quotes",
                          _schema_hash(_QUOTE_SCHEMA), "ts", "receipt_timestamp_missing")
    breadth_input = FeatureInput("cross_section", "financial_brain.features",
                                  _schema_hash(_BREADTH_SCHEMA), "business_date",
                                  "eod_prices.observed_at")

    specs = (
        ("price_return", "NSE_EQ", "1d", "close_adj[t] / close_adj[t-n] - 1", 250,
         (adjusted,), ("ret_1d", "ret_5d", "ret_20d", "ret_60d", "ret_250d"),
         ("src/financial_brain/features/indicators.py",),
         ("tests/test_phase2_features.py::test_a_feature_never_sees_a_later_price",),
         "BACKWARD_WINDOW_TESTED", ("Provider publication/availability clocks are not attached to every historical row.",)),
        ("volatility", "NSE_EQ", "1d", "sample_std(log(close_adj[t]/close_adj[t-1]), n) * sqrt(252)", 60,
         (adjusted,), ("vol_20", "vol_60", "atr_14_pct"),
         ("src/financial_brain/features/indicators.py", "src/financial_brain/features/technical.py"),
         ("tests/test_phase2_features.py::test_a_feature_never_sees_a_later_price",
          "tests/test_phase3_technical.py::test_indicators_are_null_until_enough_history_exists"),
         "BACKWARD_WINDOW_TESTED", ("Historical adjustment factors may incorporate later corporate actions; point-in-time reconstruction remains separate.",)),
        ("range", "NSE_EQ", "1d/1h", "true_range_14 / close_adj; intraday (high-low) / open", 14,
         (adjusted, minutes), ("atr_14_pct", "range_1h", "stoch_k_14", "williams_r_14"),
         ("src/financial_brain/features/technical.py", "src/financial_brain/features/intraday.py"),
         ("tests/test_phase3_technical.py::test_indicators_are_null_until_enough_history_exists",
          "tests/test_phase5_intraday.py::test_no_feature_sees_a_bar_after_the_outcome_starts"),
         "HISTORICAL_FORMULA_TESTED", ("Raw minute bars have no per-bar receipt/availability timestamp.",)),
        ("trend", "NSE_EQ", "1d", "close_adj[t] / close_adj[t-250] - 1; close_adj > trailing_sma", 250,
         (adjusted,), ("mom_12_1", "above_ma50", "above_ma200", "ma200_slope"),
         ("src/financial_brain/features/indicators.py", "src/financial_brain/regime/brain.py"),
         ("tests/test_phase2_features.py::test_a_feature_never_sees_a_later_price",),
         "BACKWARD_WINDOW_TESTED", ("Point-in-time corporate-action and constituent-universe reconstruction remain separate.",)),
        ("volume_participation", "NSE_EQ", "1m/30m/1d", "current_session_volume / prior_20_session_same_window_mean", 20,
         (adjusted, minutes, quotes), ("rvol_30", "adv20", "obv_slope_20"),
         ("src/financial_brain/features/intraday.py", "src/financial_brain/features/indicators.py"),
         ("tests/test_phase5_intraday.py::test_no_feature_sees_a_bar_after_the_outcome_starts",),
         "HISTORICAL_FORMULA_TESTED", ("Minute-bar availability is absent; intraday relative volume cannot yet prove decision-time arrival.",)),
        ("gap", "NSE_EQ", "1d", "session_open / previous_session_close - 1", 2,
         (minutes,), ("gap",), ("src/financial_brain/features/intraday.py",),
         ("tests/test_phase5_intraday.py::test_gap_uses_previous_close_and_minutes_are_in_ist_not_utc",
          "tests/test_phase5_intraday.py::test_no_feature_sees_a_bar_after_the_outcome_starts"),
         "HISTORICAL_FORMULA_TESTED", ("Minute source receipt time is not stored in the raw feature input.",)),
        ("session_vwap", "NSE_EQ", "intraday-10:30", "sum(typical_price * volume) / sum(volume), through 10:30 IST", 75,
         (minutes,), ("vwap_dev",), ("src/financial_brain/features/intraday.py",),
         ("tests/test_phase5_intraday.py::test_no_feature_sees_a_bar_after_the_outcome_starts",),
         "HISTORICAL_FORMULA_TESTED", ("No minute-level provider availability clock; online cut-off enforcement remains unwired.",)),
        ("breadth", "NSE_EQ", "1d/intraday", "cross_sectional_share(above_ma200, positive_return, above_open, above_vwap)", 1,
         (breadth_input, quotes), ("breadth_200", "advances", "declines", "above_open", "above_vwap"),
         ("src/financial_brain/regime/brain.py", "src/financial_brain/regime/breadth.py",
          "src/financial_brain/ingest/quote_archive.py"),
         ("tests/test_phase5_quote_archive.py::test_polls_are_archived_and_rebuilt_into_bars",),
         "HISTORICAL_FORMULA_TESTED", ("Universe point-in-time membership and per-poll receipt timestamps are not enforced in every breadth path.",)),
        ("liquidity", "NSE_EQ", "1d/intraday", "turnover, observed spread/depth, participation and Amihud proxy", 20,
         (adjusted, quotes), ("adv20", "spread_bps", "depth_inr", "amihud_proxy"),
         ("src/financial_brain/features/indicators.py", "src/financial_brain/features/etf_liquidity.py",
          "src/financial_brain/ingest/quote_archive.py"),
         ("tests/test_etf_liquidity.py::test_liquidity_report_combines_spread_depth_staleness_gaps_and_size_cost",),
         "HISTORICAL_FORMULA_TESTED", ("Observed spread/depth coverage and quote receipt-time coverage vary by symbol and session.",)),
    )

    families: list[CausalFeatureFamily] = []
    registry = FeatureRegistry()
    for (family_id, market, horizon, formula, window, inputs, outputs, implementation_refs,
         test_refs, pit_status, gaps) in specs:
        test_ids = tuple(test_ref.rsplit("::", 1)[1] for test_ref in test_refs)
        definition = FeatureDefinition(
            feature_id=f"{market}.{family_id}", version="1.0.0", formula=formula,
            window_bars=window, market=market, horizon=horizon, inputs=inputs,
            lag_bars=0, leakage_test_ids=test_ids, data_type="FLOAT",
        )
        registry.register(definition)
        source_hashes = []
        for ref in implementation_refs:
            source = repo / ref
            if not source.is_file():
                raise FileNotFoundError(f"feature family source is missing: {ref}")
            source_hashes.append((ref, hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()))
        for ref in test_refs:
            test_file = repo / ref.split("::", 1)[0]
            if not test_file.is_file():
                raise FileNotFoundError(f"feature family test is missing: {ref}")
            test_name = ref.rsplit("::", 1)[1]
            tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=ref.split("::", 1)[0])
            if not any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and node.name == test_name for node in tree.body):
                raise ValueError(f"feature family test reference is not defined: {ref}")
        families.append(CausalFeatureFamily(
            family_id, definition, implementation_refs, outputs, test_refs,
            pit_status, gaps, tuple(source_hashes),
        ))
    return tuple(families)


__all__ = ["CausalFeatureFamily", "build_causal_feature_families"]
