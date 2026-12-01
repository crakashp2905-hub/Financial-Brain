"""Scenario-only small-account sizing for the frozen H005/H003/P3 paper books."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from financial_brain.costs.india import CostModel
from financial_brain.execution.account_size_sweep import sweep_account_sizes


class StrategySmallAccountError(ValueError):
    """Invalid or incomplete frozen strategy inputs for small-account scenarios."""


STRATEGY_IDS = ("H005", "H003", "P3")
ACCOUNT_SIZES_INR = (50_000.0, 200_000.0, 1_000_000.0)


def sweep_frozen_strategies(*, books: dict[str, list[dict[str, Any]]],
                            prices: dict[str, float],
                            gross_return_by_symbol: dict[str, float],
                            snapshot_id: str,
                            cost_model: CostModel | None = None) -> dict[str, object]:
    """Apply fixed paper-book weights to INR 50k/2L/10L with whole-share execution.

    ``books``, prices and returns must come from the same frozen, point-in-time snapshot.
    The function never optimizes weights or chooses a winning strategy. Results are
    scenario diagnostics until the caller supplies real, evidenced snapshot inputs.
    """
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise StrategySmallAccountError("a frozen input snapshot ID is required")
    if set(books) != set(STRATEGY_IDS):
        raise StrategySmallAccountError("exactly H005, H003 and P3 frozen books are required")
    if not prices or not gross_return_by_symbol:
        raise StrategySmallAccountError("point-in-time prices and gross return inputs are required")
    if any(not math.isfinite(value) or value <= 0 for value in prices.values()):
        raise StrategySmallAccountError("all supplied prices must be finite and positive")
    if any(not math.isfinite(value) or value <= -1 for value in gross_return_by_symbol.values()):
        raise StrategySmallAccountError("gross returns must be finite and greater than -100 percent")
    all_symbols: set[str] = set()
    for strategy_id, book in books.items():
        if not isinstance(book, list) or not book:
            raise StrategySmallAccountError(f"{strategy_id} frozen book must be non-empty")
        raw_symbols = [row.get("ticker") for row in book]
        if (any(not isinstance(symbol, str) or not symbol.strip() for symbol in raw_symbols)
                or len(set(raw_symbols)) != len(raw_symbols)):
            raise StrategySmallAccountError(f"{strategy_id} must have unique symbol weights")
        symbols = [symbol for symbol in raw_symbols if isinstance(symbol, str)]
        if any(symbol not in prices or symbol not in gross_return_by_symbol for symbol in symbols):
            raise StrategySmallAccountError(f"{strategy_id} needs prices and outcomes for every symbol")
        all_symbols.update(symbols)
    model = cost_model or CostModel()
    output: dict[str, object] = {}
    for strategy_id in STRATEGY_IDS:
        sweep = sweep_account_sizes(book=books[strategy_id], prices=prices,
                                    gross_return_by_symbol=gross_return_by_symbol,
                                    account_sizes_inr=ACCOUNT_SIZES_INR,
                                    costs=model, include_impact=True)
        output[strategy_id] = {
            "book_sha256": sweep.book_sha256,
            "cost_schedule_sha256": sweep.cost_schedule_sha256,
            "weights_optimized": sweep.strategy_weights_optimized,
            "scenarios": [{"account_size_inr": point.account_size_inr,
                           "deployed_inr": point.deployed_inr, "cash_inr": point.cash_inr,
                           "shares_by_symbol": dict(point.shares_by_symbol),
                           "gross_pnl_inr": point.gross_pnl_inr,
                           "brokerage_inr": point.brokerage_inr,
                           "statutory_taxes_inr": point.statutory_taxes_inr,
                           "other_charges_inr": point.other_charges_inr,
                           "impact_estimate_inr": point.impact_estimate_inr,
                           "total_cost_inr": (point.brokerage_inr + point.statutory_taxes_inr
                                              + point.other_charges_inr + point.impact_estimate_inr),
                           "net_pnl_inr": point.net_pnl_inr,
                           "return_on_total_capital": point.return_on_total_capital,
                           "return_on_deployed_capital": point.return_on_deployed_capital}
                          for point in sweep.points],
        }
    body: dict[str, object] = {
        "schema": "fb.strategy-small-account-sweep.v1", "snapshot_id": snapshot_id,
        "account_sizes_inr": list(ACCOUNT_SIZES_INR), "strategies": output,
        "input_symbols": sorted(all_symbols), "strategy_weights_optimized": False,
        "interpretation": "SCENARIO_ONLY_NOT_A_RETURN_PROMISE_OR_STRATEGY_SELECTION",
        "limitations": ["WHOLE_SHARES_AND_CONFIGURED_COST_MODEL",
                        "NO_MARKET_IMPACT_CALIBRATION_CLAIM",
                        "INPUT_SNAPSHOT_AND_OUTCOMES_REQUIRE_EXTERNAL_EVIDENCE"],
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
