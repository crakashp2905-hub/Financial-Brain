"""Recompute a bounded set of backtest metrics from a closed-trade ledger."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, cast


class BacktestVerificationError(ValueError):
    """The submitted trade ledger or metric report is malformed or inconsistent."""


_METRIC_KEYS = {
    "trade_count",
    "gross_pnl_inr",
    "total_costs_inr",
    "net_pnl_inr",
    "win_rate",
    "profit_factor",
    "expectancy_net_inr",
}
_MONEY_QUANTUM = Decimal("0.01")
_RATIO_QUANTUM = Decimal("0.00000001")


def _decimal(value: Any, label: str) -> Decimal:
    if not isinstance(value, str) or not value.strip():
        raise BacktestVerificationError(f"{label} must be a decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise BacktestVerificationError(f"{label} is not a valid decimal") from exc
    if not result.is_finite():
        raise BacktestVerificationError(f"{label} must be finite")
    return result


def _money(value: Any, label: str) -> Decimal:
    parsed = _decimal(value, label)
    if parsed.quantize(_MONEY_QUANTUM) != parsed:
        raise BacktestVerificationError(f"{label} must have at most two decimal places")
    return parsed


def recompute_metrics(trades: list[dict[str, Any]]) -> dict[str, str | None]:
    """Recompute supported metrics; each row represents one fully closed trade."""
    if not isinstance(trades, list) or not trades:
        raise BacktestVerificationError("trades must be a nonempty list of closed trades")
    seen: set[str] = set()
    gross_total = Decimal(0)
    cost_total = Decimal(0)
    net_values: list[Decimal] = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise BacktestVerificationError(f"trade {index} must be an object")
        trade_id = trade.get("trade_id")
        if not isinstance(trade_id, str) or not trade_id.strip() or trade_id in seen:
            raise BacktestVerificationError(f"trade {index} has a missing or duplicate trade_id")
        seen.add(trade_id)
        gross = _money(trade.get("gross_pnl_inr"), f"trade {trade_id} gross_pnl_inr")
        costs = _money(trade.get("costs_inr"), f"trade {trade_id} costs_inr")
        if costs < 0:
            raise BacktestVerificationError(f"trade {trade_id} costs_inr cannot be negative")
        gross_total += gross
        cost_total += costs
        net_values.append(gross - costs)

    net_total = gross_total - cost_total
    winners = sum(value > 0 for value in net_values)
    positive = sum((value for value in net_values if value > 0), Decimal(0))
    negative = -sum((value for value in net_values if value < 0), Decimal(0))
    profit_factor = (positive / negative).quantize(_RATIO_QUANTUM, rounding=ROUND_HALF_UP) if negative else None
    win_rate = (Decimal(winners) / Decimal(len(net_values))).quantize(
        _RATIO_QUANTUM, rounding=ROUND_HALF_UP
    )
    expectancy = (net_total / Decimal(len(net_values))).quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    return {
        "trade_count": str(len(net_values)),
        "gross_pnl_inr": str(gross_total.quantize(_MONEY_QUANTUM)),
        "total_costs_inr": str(cost_total.quantize(_MONEY_QUANTUM)),
        "net_pnl_inr": str(net_total.quantize(_MONEY_QUANTUM)),
        "win_rate": str(win_rate),
        "profit_factor": str(profit_factor) if profit_factor is not None else None,
        "expectancy_net_inr": str(expectancy),
    }


def verify_submission(submission: dict[str, Any]) -> dict[str, Any]:
    """Compare submitted supported metrics with independent ledger recomputation."""
    if not isinstance(submission, dict) or submission.get("schema") != "fb.backtest-submission.v1":
        raise BacktestVerificationError("submission schema must be fb.backtest-submission.v1")
    reported = submission.get("metrics")
    if not isinstance(reported, dict) or set(reported) != _METRIC_KEYS:
        raise BacktestVerificationError(
            f"metrics must contain exactly: {', '.join(sorted(_METRIC_KEYS))}"
        )
    trades = submission.get("trades")
    if not isinstance(trades, list):
        raise BacktestVerificationError("trades must be a list of closed trades")
    expected = recompute_metrics(cast(list[dict[str, Any]], trades))
    mismatches: dict[str, dict[str, str | None]] = {}
    for key, calculated in expected.items():
        supplied = reported.get(key)
        if key == "profit_factor" and supplied is None and calculated is None:
            continue
        if key == "trade_count":
            matches = isinstance(supplied, str) and supplied == calculated
        else:
            try:
                matches = _decimal(supplied, f"metrics.{key}") == _decimal(calculated, f"calculated {key}")
            except BacktestVerificationError:
                matches = False
        if not matches:
            mismatches[key] = {"submitted": supplied if isinstance(supplied, str) else None,
                               "recomputed": calculated}
    return {
        "schema": "fb.backtest-verification.v1",
        "verified": not mismatches,
        "trade_count": expected["trade_count"],
        "recomputed_metrics": expected,
        "mismatches": mismatches,
        "scope": "closed-trade aggregate metrics only; source authenticity, open positions, benchmark, risk and statistical validity are not verified",
    }


__all__ = ["BacktestVerificationError", "recompute_metrics", "verify_submission"]
