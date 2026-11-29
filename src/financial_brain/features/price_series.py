"""Keep raw, split-adjusted and dividend-inclusive price series distinct."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from financial_brain.corpactions.actions import price_factor


class PriceSeriesError(ValueError):
    """Invalid price history or unsupported corporate-action arithmetic."""


@dataclass(frozen=True, slots=True)
class RawClose:
    session: date
    close: float


@dataclass(frozen=True, slots=True)
class PriceAction:
    ex_date: date
    action_type: Literal["SPLIT", "BONUS", "DIVIDEND"]
    ratio_from: float | None = None
    ratio_to: float | None = None
    amount: float | None = None


def reconcile_price_series(prices: list[RawClose], actions: list[PriceAction]) -> dict[str, Any]:
    """Reconstruct explicit raw, split-adjusted and total-return price tracks.

    Dividend amounts on a date with a split/bonus are interpreted per post-action
    share. Rights issues, mergers and spin-offs are refused because their economic
    consideration cannot be derived from these fields alone.
    """
    if len(prices) < 2:
        raise PriceSeriesError("at least two raw closes are required for reconciliation")
    if any(not isinstance(row.session, date) or not math.isfinite(row.close) or row.close <= 0
           for row in prices):
        raise PriceSeriesError("raw close rows require dates and positive finite close prices")
    sessions = [row.session for row in prices]
    if sessions != sorted(sessions) or len(set(sessions)) != len(sessions):
        raise PriceSeriesError("raw close sessions must be unique and strictly increasing")
    by_date: dict[date, list[PriceAction]] = {}
    for action in actions:
        if action.action_type not in {"SPLIT", "BONUS", "DIVIDEND"}:
            raise PriceSeriesError("only split, bonus and cash-dividend actions are supported")
        if action.ex_date not in sessions[1:]:
            raise PriceSeriesError("each corporate action needs a preceding and matching ex-date close")
        by_date.setdefault(action.ex_date, []).append(action)

    share_multipliers: dict[date, float] = {}
    dividends: dict[date, float] = {}
    for session, same_day in by_date.items():
        multiplier, dividend = 1.0, 0.0
        for action in same_day:
            if action.action_type in {"SPLIT", "BONUS"}:
                factor = price_factor({"action_type": action.action_type,
                                       "ratio_from": action.ratio_from,
                                       "ratio_to": action.ratio_to})
                if factor is None or factor <= 0:
                    raise PriceSeriesError("split/bonus requires valid share ratios")
                multiplier *= 1.0 / factor
            else:
                if action.amount is None or not math.isfinite(action.amount) or action.amount <= 0:
                    raise PriceSeriesError("cash dividend needs a positive finite amount")
                dividend += action.amount
        previous = prices[sessions.index(session) - 1].close
        if dividend and dividend >= previous / multiplier:
            raise PriceSeriesError("cash dividend must be below prior close per post-action share")
        share_multipliers[session], dividends[session] = multiplier, dividend

    split_adjusted = []
    for row in prices:
        factor = 1.0
        for future_date, multiplier in share_multipliers.items():
            if future_date > row.session:
                factor /= multiplier
        split_adjusted.append(row.close * factor)

    total_return_index = [100.0]
    period_evidence = []
    for index in range(1, len(prices)):
        session, previous, current = sessions[index], prices[index - 1].close, prices[index].close
        multiplier = share_multipliers.get(session, 1.0)
        dividend = dividends.get(session, 0.0)
        gross_factor = (current * multiplier + dividend * multiplier) / previous
        if not math.isfinite(gross_factor) or gross_factor <= 0:
            raise PriceSeriesError("corporate-action arithmetic produced an invalid total-return factor")
        total_return_index.append(total_return_index[-1] * gross_factor)
        period_evidence.append({
            "session": session.isoformat(), "raw_previous_close": previous,
            "raw_current_close": current, "share_multiplier": multiplier,
            "cash_dividend_per_post_action_share": dividend,
            "split_adjusted_return": current * multiplier / previous - 1.0,
            "total_return": gross_factor - 1.0,
            "reconciled": True,
        })
    total_return_price = [prices[0].close * value / 100.0 for value in total_return_index]
    return {
        "schema": "fb.price-series-reconciliation.v1",
        "raw_close": [{"session": row.session.isoformat(), "close": row.close} for row in prices],
        "split_adjusted_close": [{"session": row.session.isoformat(), "close": value}
                                 for row, value in zip(prices, split_adjusted, strict=True)],
        "total_return_index": [{"session": row.session.isoformat(), "value": value}
                               for row, value in zip(prices, total_return_index, strict=True)],
        "total_return_price": [{"session": row.session.isoformat(), "close": value}
                               for row, value in zip(prices, total_return_price, strict=True)],
        "period_reconciliation": period_evidence,
        "action_coverage": "COMPLETE_FOR_SUPPLIED_ACTIONS",
        "limitations": ["The result is only as complete as supplied corporate actions and raw closes.",
                        "Rights, mergers, spin-offs, taxes, withholding and reinvestment timing are not modeled."],
    }
