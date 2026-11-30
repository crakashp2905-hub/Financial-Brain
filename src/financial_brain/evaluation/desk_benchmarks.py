"""Frozen benchmark compatibility contracts by desk, asset class, and horizon.

This validates the comparison basis only; benchmark returns and source provenance
remain caller supplied. It intentionally rejects a common index benchmark across
incompatible desks and instruments.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from statistics import fmean
from typing import Sequence


class DeskBenchmarkError(ValueError):
    """A desk benchmark is incompatible, misaligned, or incomplete."""


_CONTRACTS: dict[tuple[str, str], tuple[str, str]] = {
    ("SWING", "EQUITY"): ("EQUITY_TRI", "TRI_DECIMAL_RETURN"),
    ("INTRADAY", "EQUITY"): ("CASH_RATE", "DECIMAL_RETURN"),
    ("ETF", "ETF"): ("ETF_TRI", "TRI_DECIMAL_RETURN"),
    ("OPTIONS", "OPTION"): ("OPTION_RISK_CAPITAL", "RISK_CAPITAL_BPS"),
    ("MUTUAL_FUND", "MUTUAL_FUND"): ("MF_CATEGORY_TRI", "TRI_DECIMAL_RETURN"),
}


@dataclass(frozen=True, slots=True)
class DeskBenchmarkPlan:
    desk: str
    asset_class: str
    horizon: str
    benchmark_id: str
    benchmark_kind: str
    return_basis: str
    capital_basis_inr: float
    includes_cash_days: bool
    strategy_risk_basis: str | None = None
    benchmark_risk_basis: str | None = None

    def __post_init__(self) -> None:
        if (not isinstance(self.desk, str) or not isinstance(self.asset_class, str)
                or not self.desk.strip() or not self.asset_class.strip()):
            raise DeskBenchmarkError("desk and asset class are required strings")
        key = (self.desk, self.asset_class)
        contract = _CONTRACTS.get(key)
        if contract is None:
            raise DeskBenchmarkError(f"no approved benchmark contract for {key}")
        expected_kind, expected_return_basis = contract
        if self.benchmark_kind != expected_kind or self.return_basis != expected_return_basis:
            raise DeskBenchmarkError(
                f"{self.desk}/{self.asset_class} requires {expected_kind} on {expected_return_basis}"
            )
        for name, value in (("horizon", self.horizon), ("benchmark_id", self.benchmark_id)):
            if not isinstance(value, str) or not value.strip():
                raise DeskBenchmarkError(f"{name} is required")
        if (isinstance(self.capital_basis_inr, bool)
                or not isinstance(self.capital_basis_inr, (int, float))
                or not math.isfinite(self.capital_basis_inr) or self.capital_basis_inr <= 0):
            raise DeskBenchmarkError("fixed capital basis must be finite and positive")
        if type(self.includes_cash_days) is not bool or not self.includes_cash_days:
            raise DeskBenchmarkError("matched benchmark series must include cash/no-trade sessions")
        if self.desk == "OPTIONS":
            allowed = {"MAX_LOSS", "MARGIN_AT_RISK"}
            if (not isinstance(self.strategy_risk_basis, str)
                    or self.strategy_risk_basis not in allowed
                    or self.benchmark_risk_basis != self.strategy_risk_basis):
                raise DeskBenchmarkError(
                    "options require the same explicit MAX_LOSS or MARGIN_AT_RISK return denominator"
                )
        elif self.strategy_risk_basis is not None or self.benchmark_risk_basis is not None:
            raise DeskBenchmarkError("risk-capital denominators are reserved for options comparisons")

    def body(self) -> dict[str, str | float | bool | None]:
        return {
            "desk": self.desk,
            "asset_class": self.asset_class,
            "horizon": self.horizon,
            "benchmark_id": self.benchmark_id,
            "benchmark_kind": self.benchmark_kind,
            "return_basis": self.return_basis,
            "capital_basis_inr": float(self.capital_basis_inr),
            "includes_cash_days": self.includes_cash_days,
            "strategy_risk_basis": self.strategy_risk_basis,
            "benchmark_risk_basis": self.benchmark_risk_basis,
        }

    def sha256(self) -> str:
        raw = json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def compare_desk_benchmark(
    *, plan: DeskBenchmarkPlan,
    strategy_session_ids: Sequence[str],
    strategy_returns: Sequence[float],
    strategy_return_basis: str,
    benchmark_session_ids: Sequence[str],
    benchmark_returns: Sequence[float],
    benchmark_return_basis: str,
    strategy_risk_basis: str | None = None,
    benchmark_risk_basis: str | None = None,
) -> dict[str, object]:
    """Return a hash-bound matched active-return summary without a profit verdict."""
    if not isinstance(plan, DeskBenchmarkPlan):
        raise DeskBenchmarkError("a validated DeskBenchmarkPlan is required")
    strategy_days = tuple(strategy_session_ids)
    benchmark_days = tuple(benchmark_session_ids)
    if not strategy_days or strategy_days != benchmark_days:
        raise DeskBenchmarkError("strategy and benchmark must have identical ordered session IDs")
    if any(not isinstance(day, str) or not day.strip() for day in strategy_days):
        raise DeskBenchmarkError("session IDs must be nonempty and unique")
    if len(set(strategy_days)) != len(strategy_days):
        raise DeskBenchmarkError("session IDs must be nonempty and unique")
    try:
        session_dates = tuple(date.fromisoformat(day) for day in strategy_days)
    except ValueError as exc:
        raise DeskBenchmarkError("session IDs must be ISO market-session dates") from exc
    if tuple(sorted(session_dates)) != session_dates or len(set(session_dates)) != len(session_dates):
        raise DeskBenchmarkError("sessions must be unique and chronologically ordered")
    if len(strategy_returns) != len(strategy_days) or len(benchmark_returns) != len(benchmark_days):
        raise DeskBenchmarkError("each matched session needs one strategy and benchmark return")
    if strategy_return_basis != plan.return_basis or benchmark_return_basis != plan.return_basis:
        raise DeskBenchmarkError("strategy and benchmark return bases must match the frozen plan")
    if (strategy_risk_basis != plan.strategy_risk_basis
            or benchmark_risk_basis != plan.benchmark_risk_basis):
        raise DeskBenchmarkError("strategy and benchmark risk denominators must match the frozen plan")
    all_returns = (*strategy_returns, *benchmark_returns)
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) for value in all_returns):
        raise DeskBenchmarkError("matched returns must be finite numeric values")
    if plan.return_basis != "RISK_CAPITAL_BPS" and any(value <= -1 for value in all_returns):
        raise DeskBenchmarkError("decimal total returns cannot be -100% or lower")
    active = [float(strategy) - float(benchmark)
              for strategy, benchmark in zip(strategy_returns, benchmark_returns, strict=True)]
    body = {
        "schema": "fb.evaluation.desk_benchmark_comparison.v1",
        "plan_sha256": plan.sha256(),
        "benchmark_id": plan.benchmark_id,
        "desk": plan.desk,
        "asset_class": plan.asset_class,
        "horizon": plan.horizon,
        "return_basis": plan.return_basis,
        "risk_basis": plan.strategy_risk_basis,
        "session_ids": list(strategy_days),
        "active_returns": active,
        "mean_active_return": fmean(active),
        "observations": len(active),
        "profitability_claimed": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode("utf-8")).hexdigest()
    return {**body, "comparison_sha256": digest,
            "limitations": [
                "Benchmark instrument, total-return construction, and data provenance are caller supplied.",
                "A matched mean is descriptive and is not a dependence-aware significance or profitability verdict.",
                "Cash-day inclusion is asserted by the frozen plan; full exchange-calendar coverage is not verified.",
            ]}
