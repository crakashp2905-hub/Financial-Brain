"""Fail-closed diagnostics for collapsed or operationally pathological policies."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass


class PolicyCollapseError(ValueError):
    """Malformed action stream or diagnostic thresholds."""


@dataclass(frozen=True, slots=True)
class PolicyStep:
    sequence: int
    action: str
    equity: float
    gross_exposure: float
    turnover_fraction: float
    quantity_before: float
    quantity_after: float
    liquidation_reason: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyCollapseThresholds:
    minimum_steps: int = 20
    constant_action_share: float = 0.98
    maximum_gross_leverage: float = 2.0
    maximum_mean_turnover_fraction: float = 0.50
    maximum_trade_action_rate: float = 0.50

    def __post_init__(self) -> None:
        if type(self.minimum_steps) is not int or self.minimum_steps < 2:
            raise PolicyCollapseError("minimum_steps must be at least two")
        bounded = (self.constant_action_share, self.maximum_trade_action_rate)
        if any(isinstance(value, bool) or not math.isfinite(value) or not 0 < value <= 1
               for value in bounded):
            raise PolicyCollapseError("action-share thresholds must be in (0, 1]")
        nonnegative = (self.maximum_gross_leverage, self.maximum_mean_turnover_fraction)
        if any(isinstance(value, bool) or not math.isfinite(value) or value < 0
               for value in nonnegative):
            raise PolicyCollapseError("leverage and turnover limits must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class PolicyCollapseReport:
    steps: int
    action_counts: dict[str, int]
    maximum_action_share: float
    maximum_gross_leverage: float
    mean_turnover_fraction: float
    trade_action_rate: float
    silent_liquidation_sequences: tuple[int, ...]
    reasons: tuple[str, ...]
    input_sha256: str
    collapsed: bool
    research_only: bool = True
    promotion_authorized: bool = False


def diagnose_policy_collapse(steps: tuple[PolicyStep, ...], *,
                             thresholds: PolicyCollapseThresholds = PolicyCollapseThresholds()
                             ) -> PolicyCollapseReport:
    """Detect configured collapse conditions without inferring intended positions."""
    if not isinstance(thresholds, PolicyCollapseThresholds):
        raise PolicyCollapseError("typed collapse thresholds are required")
    if not isinstance(steps, tuple) or len(steps) < thresholds.minimum_steps:
        raise PolicyCollapseError("ordered stream must meet minimum_steps")
    for expected, step in enumerate(steps):
        if not isinstance(step, PolicyStep) or step.sequence != expected:
            raise PolicyCollapseError("step sequence must be contiguous and start at zero")
        if not isinstance(step.action, str) or not step.action.strip():
            raise PolicyCollapseError("action identity is required")
        numbers = (step.equity, step.gross_exposure, step.turnover_fraction,
                   step.quantity_before, step.quantity_after)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in numbers):
            raise PolicyCollapseError("policy step metrics must be finite numbers")
        if step.equity <= 0 or min(step.gross_exposure, step.turnover_fraction,
                                   step.quantity_before, step.quantity_after) < 0:
            raise PolicyCollapseError("equity must be positive and exposure, turnover, quantity nonnegative")
        if step.liquidation_reason is not None and (not isinstance(step.liquidation_reason, str)
                                                     or not step.liquidation_reason.strip()):
            raise PolicyCollapseError("liquidation reason must be nonempty when supplied")
    counts = Counter(step.action for step in steps)
    maximum_share = max(counts.values()) / len(steps)
    leverage = max(step.gross_exposure / step.equity for step in steps)
    mean_turnover = math.fsum(step.turnover_fraction for step in steps) / len(steps)
    trading_actions = {"ENTER", "BUY", "SELL", "REDUCE", "EXIT", "REBALANCE"}
    trade_rate = sum(step.action.upper() in trading_actions for step in steps) / len(steps)
    silent = tuple(step.sequence for step in steps
                   if step.quantity_before > 0 and step.quantity_after == 0
                   and step.action.upper() != "EXIT" and step.liquidation_reason is None)
    reasons: list[str] = []
    if maximum_share >= thresholds.constant_action_share:
        reasons.append("CONSTANT_ACTION_COLLAPSE")
    if leverage > thresholds.maximum_gross_leverage:
        reasons.append("EXCESSIVE_GROSS_LEVERAGE")
    if mean_turnover > thresholds.maximum_mean_turnover_fraction:
        reasons.append("EXCESSIVE_TURNOVER")
    if trade_rate > thresholds.maximum_trade_action_rate:
        reasons.append("EXCESSIVE_TRADE_ACTION_RATE")
    if silent:
        reasons.append("SILENT_LIQUIDATION")
    body = {"steps": [{"sequence": s.sequence, "action": s.action, "equity": s.equity,
                       "gross_exposure": s.gross_exposure, "turnover_fraction": s.turnover_fraction,
                       "quantity_before": s.quantity_before, "quantity_after": s.quantity_after,
                       "liquidation_reason": s.liquidation_reason} for s in steps],
            "thresholds": {name: getattr(thresholds, name)
                           for name in thresholds.__dataclass_fields__}}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return PolicyCollapseReport(len(steps), dict(sorted(counts.items())), maximum_share,
                                leverage, mean_turnover, trade_rate, silent,
                                tuple(reasons), digest, bool(reasons))


__all__ = ["PolicyCollapseError", "PolicyCollapseReport", "PolicyCollapseThresholds",
           "PolicyStep", "diagnose_policy_collapse"]
