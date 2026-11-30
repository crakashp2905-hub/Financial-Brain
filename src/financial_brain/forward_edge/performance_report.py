"""Consolidated, cost-aware paper-book performance and capacity diagnostics."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from datetime import date, datetime
from itertools import groupby


class PerformanceReportError(ValueError):
    """Invalid or incomplete paper performance evidence."""


@dataclass(frozen=True)
class PerformanceSession:
    session: date
    net_return: float
    traded_notional: float
    opening_equity: float
    gross_exposure: float
    net_exposure: float
    supported_capacity_notional: float


@dataclass(frozen=True)
class PerformanceTrade:
    net_pnl_inr: float
    traded_notional: float


@dataclass(frozen=True)
class LongHorizonRiskSession:
    """One complete scheduled session needed for long-horizon portfolio risk reporting."""

    session: date
    net_return: float
    opening_equity: float
    cash_weight: float
    benchmark_return: float
    cash_return: float
    source_ids: tuple[tuple[str, str], ...] = ()
    source_hashes: tuple[tuple[str, str], ...] = ()
    source_available_at_utc: tuple[tuple[str, str], ...] = ()
    cash_weight_basis: str = "CALLER_SUPPLIED"


def _compound(values: list[float]) -> float:
    return math.prod(1.0 + value for value in values) - 1.0


def build_performance_report(*, sessions: tuple[PerformanceSession, ...],
                              trades: tuple[PerformanceTrade, ...],
                              risk_free_daily: float = 0.0,
                              annualization_sessions: int = 250) -> dict[str, object]:
    """Summarize returns, tail/drawdown, turnover, trade quality, exposure and capacity.

    Requires every scheduled session, including cash days, and already-net returns. This
    deterministic descriptive report does not provide inferential confidence intervals.
    """
    if len(sessions) < 2 or not trades:
        raise PerformanceReportError("at least two sessions and one resolved trade are required")
    dates = tuple(row.session for row in sessions)
    if tuple(sorted(dates)) != dates or len(set(dates)) != len(dates):
        raise PerformanceReportError("sessions must be unique and chronological")
    if type(annualization_sessions) is not int or annualization_sessions <= 0:
        raise PerformanceReportError("annualization sessions must be a positive integer")
    values = [risk_free_daily, *(value for row in sessions for value in (
        row.net_return, row.traded_notional, row.opening_equity, row.gross_exposure,
        row.net_exposure, row.supported_capacity_notional)),
        *(value for trade in trades for value in (trade.net_pnl_inr, trade.traded_notional))]
    if any(not math.isfinite(float(value)) for value in values):
        raise PerformanceReportError("all performance inputs must be finite")
    if any(row.net_return <= -1 for row in sessions):
        raise PerformanceReportError("session loss cannot exhaust equity")
    if any(row.traded_notional < 0 or row.opening_equity <= 0 or row.gross_exposure < 0
           or row.supported_capacity_notional < 0 for row in sessions):
        raise PerformanceReportError("notional, equity, exposure and capacity must be valid")
    if any(trade.traded_notional <= 0 for trade in trades):
        raise PerformanceReportError("resolved trade notional must be positive")

    returns = [float(row.net_return) for row in sessions]
    excess = [value - risk_free_daily for value in returns]
    mean_excess = sum(excess) / len(excess)
    sample_var = sum((value - mean_excess) ** 2 for value in excess) / (len(excess) - 1)
    daily_std = math.sqrt(sample_var)
    downside_dev = math.sqrt(sum(min(value, 0.0) ** 2 for value in excess) / len(excess))
    equity = peak = 1.0
    max_dd = 0.0
    max_dd_duration = current_dd_duration = 0
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        drawdown = (peak - equity) / peak
        if drawdown > 0:
            current_dd_duration += 1
            max_dd_duration = max(max_dd_duration, current_dd_duration)
        else:
            current_dd_duration = 0
        max_dd = max(max_dd, drawdown)

    weeks = []
    months = []
    for _, group in groupby(sessions, key=lambda row: (row.session.isocalendar().year,
                                                       row.session.isocalendar().week)):
        weeks.append(_compound([row.net_return for row in group]))
    for _, group in groupby(sessions, key=lambda row: (row.session.year, row.session.month)):
        months.append(_compound([row.net_return for row in group]))
    bottom_count = max(1, math.ceil(0.05 * len(returns)))
    tail = sorted(returns)[:bottom_count]
    longest_loss_run = max((sum(1 for _ in group) for value, group in
                            groupby(returns, key=lambda value: value < 0) if value), default=0)
    trade_bps = [trade.net_pnl_inr / trade.traded_notional * 10_000 for trade in trades]
    total_capacity = sum(row.supported_capacity_notional for row in sessions)
    total_traded = sum(row.traded_notional for row in sessions)
    report: dict[str, object] = {
        "sessions": len(sessions),
        "resolved_trades": len(trades),
        "compounded_net_return": _compound(returns),
        "annualized_sharpe": (mean_excess / daily_std * math.sqrt(annualization_sessions)
                              if daily_std > 0 else None),
        "annualized_sortino": (mean_excess / downside_dev * math.sqrt(annualization_sessions)
                               if downside_dev > 0 else None),
        "max_drawdown": max_dd,
        "max_drawdown_duration_sessions": max_dd_duration,
        "worst_day_net_return": min(returns),
        "worst_week_net_return": min(weeks),
        "worst_month_net_return": min(months),
        "longest_consecutive_loss_days": longest_loss_run,
        "historical_cvar_95_daily_return": sum(tail) / len(tail),
        "cumulative_turnover_x_average_opening_equity": total_traded / (
            sum(row.opening_equity for row in sessions) / len(sessions)),
        "mean_net_basis_points_per_trade": sum(trade_bps) / len(trade_bps),
        "notional_weighted_net_basis_points_per_trade": (
            sum(trade.net_pnl_inr for trade in trades) / sum(trade.traded_notional for trade in trades) * 10_000),
        "average_gross_exposure": sum(row.gross_exposure for row in sessions) / len(sessions),
        "maximum_gross_exposure": max(row.gross_exposure for row in sessions),
        "average_net_exposure": sum(row.net_exposure for row in sessions) / len(sessions),
        "maximum_absolute_net_exposure": max(abs(row.net_exposure) for row in sessions),
        "capacity_supported_notional": total_capacity,
        "traded_notional": total_traded,
        "capacity_utilization": total_traded / total_capacity if total_capacity > 0 else None,
        "interpretation": "descriptive, after-cost; unresolved trade outcomes must be reported separately",
        "confidence_intervals": "NOT_COMPUTED_USE_STATIONARY_BLOCK_RISK_REPORT",
    }
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()
    return report


def build_long_horizon_risk_report(*, sessions: tuple[LongHorizonRiskSession, ...],
                                   rolling_window_sessions: int = 250,
                                   ruin_horizon_sessions: int = 250,
                                   ruin_threshold_fraction: float = 0.5,
                                   bootstrap_paths: int = 2000,
                                   block_size: int = 10,
                                   minimum_history_sessions: int = 250,
                                   seed: int = 1729) -> dict[str, object]:
    """Report drawdown, underwater time, CVaR, cash drag and block-bootstrap ruin risk.

    Ruin probability is the fraction of seeded circular-block bootstrap paths whose equity
    reaches ``ruin_threshold_fraction`` within the requested horizon. It is conditional on
    the supplied net-return history and is not a forecast guarantee. All scheduled cash days
    must be included. Cash drag is the foregone benchmark-minus-cash return on the reported
    cash allocation, valued at each session's opening equity.
    """
    if not sessions:
        raise PerformanceReportError("long-horizon scheduled sessions are required")
    positive_ints = (rolling_window_sessions, ruin_horizon_sessions, bootstrap_paths,
                     block_size, minimum_history_sessions)
    if any(type(value) is not int or value <= 0 for value in positive_ints):
        raise PerformanceReportError("risk report windows, paths, block and minimum history must be positive integers")
    if type(seed) is not int:
        raise PerformanceReportError("bootstrap seed must be an integer")
    if (not math.isfinite(ruin_threshold_fraction)
            or not 0 < ruin_threshold_fraction < 1):
        raise PerformanceReportError("ruin threshold must be a finite fraction in (0, 1)")
    dates = tuple(row.session for row in sessions)
    if dates != tuple(sorted(dates)) or len(set(dates)) != len(dates):
        raise PerformanceReportError("long-horizon sessions must be unique and chronological")
    for row in sessions:
        values = (row.net_return, row.opening_equity, row.cash_weight,
                  row.benchmark_return, row.cash_return)
        if any(not math.isfinite(float(value)) for value in values):
            raise PerformanceReportError("long-horizon risk inputs must be finite")
        if (row.net_return <= -1 or row.benchmark_return <= -1 or row.cash_return <= -1
                or row.opening_equity <= 0 or not 0 <= row.cash_weight <= 1):
            raise PerformanceReportError("returns, opening equity or cash weight are out of bounds")
        if (not row.cash_weight_basis.strip()
                or tuple(sorted(row.source_ids)) != row.source_ids
                or tuple(sorted(row.source_hashes)) != row.source_hashes
                or tuple(sorted(row.source_available_at_utc)) != row.source_available_at_utc
                or {key for key, _ in row.source_ids} != {key for key, _ in row.source_hashes}
                or {key for key, _ in row.source_ids} != {key for key, _ in row.source_available_at_utc}
                or any(not key.strip() or not source.strip() for key, source in row.source_ids)
                or any(not key.strip() or len(digest) != 64
                       or any(char not in "0123456789abcdef" for char in digest)
                       for key, digest in row.source_hashes)):
            raise PerformanceReportError("long-horizon input source identities or hashes are malformed")
        for key, available_at in row.source_available_at_utc:
            if not isinstance(key, str) or not key.strip() or not isinstance(available_at, str):
                raise PerformanceReportError("long-horizon source availability clocks are malformed")
            try:
                instant = datetime.fromisoformat(available_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise PerformanceReportError("long-horizon source availability clock is invalid") from exc
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise PerformanceReportError("long-horizon source availability clock lacks timezone")

    returns = [float(row.net_return) for row in sessions]
    equity = peak = 1.0
    max_drawdown = 0.0
    underwater_sessions = 0
    longest_underwater = current_underwater = 0
    drawdowns: list[float] = []
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        drawdown = (peak - equity) / peak
        drawdowns.append(drawdown)
        max_drawdown = max(max_drawdown, drawdown)
        if drawdown > 0:
            underwater_sessions += 1
            current_underwater += 1
            longest_underwater = max(longest_underwater, current_underwater)
        else:
            current_underwater = 0

    cvar_count = max(1, math.ceil(0.05 * len(returns)))
    worst_returns = sorted(returns)[:cvar_count]
    cvar_loss = max(0.0, -sum(worst_returns) / len(worst_returns))
    cash_drag_inr = sum(row.opening_equity * row.cash_weight
                        * (row.benchmark_return - row.cash_return) for row in sessions)
    rolling_drawdowns: list[float] = []
    if len(returns) >= rolling_window_sessions:
        for start in range(len(returns) - rolling_window_sessions + 1):
            window_equity = window_peak = 1.0
            window_max = 0.0
            for value in returns[start:start + rolling_window_sessions]:
                window_equity *= 1 + value
                window_peak = max(window_peak, window_equity)
                window_max = max(window_max, (window_peak - window_equity) / window_peak)
            rolling_drawdowns.append(window_max)

    ruin_probability: float | None = None
    ruin_interval: tuple[float, float] | None = None
    if len(returns) >= minimum_history_sessions:
        rng = random.Random(seed)
        ruined = 0
        for _ in range(bootstrap_paths):
            simulated_equity = 1.0
            observations = 0
            while observations < ruin_horizon_sessions and simulated_equity > ruin_threshold_fraction:
                start = rng.randrange(len(returns))
                for offset in range(block_size):
                    simulated_equity *= 1 + returns[(start + offset) % len(returns)]
                    observations += 1
                    if simulated_equity <= ruin_threshold_fraction or observations >= ruin_horizon_sessions:
                        break
            ruined += simulated_equity <= ruin_threshold_fraction
        ruin_probability = ruined / bootstrap_paths
        # Wilson 95% interval communicates Monte Carlo error without a normal approximation at 0/1.
        z = 1.959963984540054
        denominator = 1 + z * z / bootstrap_paths
        center = (ruin_probability + z * z / (2 * bootstrap_paths)) / denominator
        half = z * math.sqrt(ruin_probability * (1 - ruin_probability) / bootstrap_paths
                             + z * z / (4 * bootstrap_paths ** 2)) / denominator
        ruin_interval = (max(0.0, center - half), min(1.0, center + half))

    report: dict[str, object] = {
        "schema": "fb.long_horizon_portfolio_risk.v1",
        "sessions": len(sessions),
        "input_evidence": [{
            "session": row.session.isoformat(),
            "net_return": row.net_return,
            "opening_equity": row.opening_equity,
            "cash_weight": row.cash_weight,
            "benchmark_return": row.benchmark_return,
            "cash_return": row.cash_return,
            "source_ids": dict(row.source_ids),
            "source_sha256": dict(row.source_hashes),
            "source_available_at_utc": dict(row.source_available_at_utc),
            "cash_weight_basis": row.cash_weight_basis,
        } for row in sessions],
        "evidence_status": "SUFFICIENT" if len(sessions) >= minimum_history_sessions else "INSUFFICIENT",
        "rolling_window_sessions": rolling_window_sessions,
        "rolling_max_drawdown": max(rolling_drawdowns) if rolling_drawdowns else None,
        "rolling_max_drawdown_windows": len(rolling_drawdowns),
        "observed_max_drawdown": max_drawdown,
        "time_underwater_sessions": underwater_sessions,
        "time_underwater_fraction": underwater_sessions / len(sessions),
        "longest_time_underwater_sessions": longest_underwater,
        "historical_cvar_95_loss_fraction": cvar_loss,
        "cash_drag_inr": cash_drag_inr,
        "cash_drag_definition": "opening_equity * cash_weight * (benchmark_return - cash_return), summed by session",
        "ruin_threshold_fraction": ruin_threshold_fraction,
        "ruin_horizon_sessions": ruin_horizon_sessions,
        "ruin_probability": ruin_probability,
        "ruin_probability_wilson_95": ruin_interval,
        "ruin_bootstrap": {"method": "circular_block", "paths": bootstrap_paths,
                           "block_size_sessions": block_size, "seed": seed,
                           "minimum_history_sessions": minimum_history_sessions},
        "limitations": "historical conditional scenario estimate; not a guaranteed forecast or profitability claim",
    }
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()
    return report
