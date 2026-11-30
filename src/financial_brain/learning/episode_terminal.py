"""Explicit financial episode boundaries for ruin, liquidation, and missing data."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum


class EpisodeTerminalError(ValueError):
    """Invalid financial episode boundary evidence."""


class TerminalReason(StrEnum):
    CONTINUES = "CONTINUES"
    SCHEDULED_END = "SCHEDULED_END"
    RUIN = "RUIN"
    FORCED_LIQUIDATION = "FORCED_LIQUIDATION"
    MISSING_DATA_TRUNCATION = "MISSING_DATA_TRUNCATION"


@dataclass(frozen=True, slots=True)
class EpisodeBoundaryInput:
    starting_equity: float
    ending_equity_after_costs: float
    ruin_equity_floor: float = 0.0
    scheduled_end: bool = False
    forced_liquidation: bool = False
    missing_data: bool = False


@dataclass(frozen=True, slots=True)
class EpisodeBoundary:
    reason: TerminalReason
    terminal: bool
    truncated: bool
    bootstrap_allowed: bool
    ending_equity: float
    net_episode_return: float
    lost_equity_fraction: float
    receipt_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def resolve_episode_boundary(value: EpisodeBoundaryInput) -> EpisodeBoundary:
    """Resolve terminal state; ruin/liquidation are terminal and never bootstrapped."""
    if not isinstance(value, EpisodeBoundaryInput):
        raise EpisodeTerminalError("typed episode boundary evidence is required")
    numbers = (value.starting_equity, value.ending_equity_after_costs, value.ruin_equity_floor)
    if any(isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number)
           for number in numbers):
        raise EpisodeTerminalError("equity inputs must be finite numbers")
    if value.starting_equity <= 0 or value.ruin_equity_floor < 0:
        raise EpisodeTerminalError("starting equity must be positive and ruin floor nonnegative")
    flags = (value.scheduled_end, value.forced_liquidation, value.missing_data)
    if any(type(flag) is not bool for flag in flags):
        raise EpisodeTerminalError("episode boundary flags must be booleans")
    if value.forced_liquidation and value.missing_data:
        raise EpisodeTerminalError("forced liquidation cannot be classified from missing outcome data")

    if value.missing_data:
        reason, terminal, truncated, bootstrap = TerminalReason.MISSING_DATA_TRUNCATION, False, True, False
    elif value.ending_equity_after_costs <= value.ruin_equity_floor:
        reason, terminal, truncated, bootstrap = TerminalReason.RUIN, True, False, False
    elif value.forced_liquidation:
        reason, terminal, truncated, bootstrap = TerminalReason.FORCED_LIQUIDATION, True, False, False
    elif value.scheduled_end:
        reason, terminal, truncated, bootstrap = TerminalReason.SCHEDULED_END, True, False, False
    else:
        reason, terminal, truncated, bootstrap = TerminalReason.CONTINUES, False, False, True
    net_return = (value.ending_equity_after_costs - value.starting_equity) / value.starting_equity
    body = {"schema": "fb.learning.episode_boundary.v1", "reason": reason.value,
            "terminal": terminal, "truncated": truncated, "bootstrap_allowed": bootstrap,
            "starting_equity": value.starting_equity,
            "ending_equity_after_costs": value.ending_equity_after_costs,
            "ruin_equity_floor": value.ruin_equity_floor,
            "net_episode_return": net_return,
            "lost_equity_fraction": max(0.0, -net_return),
            "scheduled_end": value.scheduled_end,
            "forced_liquidation": value.forced_liquidation,
            "missing_data": value.missing_data}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return EpisodeBoundary(reason, terminal, truncated, bootstrap,
                          value.ending_equity_after_costs, net_return,
                          max(0.0, -net_return), digest)


__all__ = ["EpisodeBoundary", "EpisodeBoundaryInput", "EpisodeTerminalError",
           "TerminalReason", "resolve_episode_boundary"]
