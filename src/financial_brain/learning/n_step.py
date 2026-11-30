"""Economic n-step TD targets that stop at session/contract boundaries."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum


class NStepError(ValueError):
    """Invalid n-step sequence, cost, termination or open-position settlement."""


class TerminationReason(StrEnum):
    CONTINUE = "CONTINUE"
    SESSION_CLOSE = "SESSION_CLOSE"
    CONTRACT_SETTLEMENT = "CONTRACT_SETTLEMENT"
    EPISODE_END = "EPISODE_END"
    RISK_LIMIT = "RISK_LIMIT"


@dataclass(frozen=True, slots=True)
class EconomicStep:
    episode_id: str
    sequence: int
    state_id: str
    action: str
    gross_reward: float
    fees: float
    next_state_id: str | None
    outstanding_quantity: float
    termination: TerminationReason
    liquidation_gross_pnl: float | None = None
    liquidation_fees: float | None = None
    settlement_resolved: bool = True
    source_sha256: str = ""

    def __post_init__(self) -> None:
        for field in ("episode_id", "state_id", "action"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise NStepError(f"{field} is required")
        if type(self.sequence) is not int or self.sequence < 0:
            raise NStepError("sequence must be a non-negative integer")
        for field in ("gross_reward", "fees", "outstanding_quantity"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise NStepError(f"{field} must be finite")
        if self.fees < 0:
            raise NStepError("fees cannot be negative")
        if not isinstance(self.termination, TerminationReason):
            raise NStepError("termination reason must be typed")
        if type(self.settlement_resolved) is not bool:
            raise NStepError("settlement resolution flag must be boolean")
        if self.termination is TerminationReason.CONTINUE:
            if not isinstance(self.next_state_id, str) or not self.next_state_id.strip():
                raise NStepError("continuing step requires a next state")
            if self.liquidation_gross_pnl is not None or self.liquidation_fees is not None:
                raise NStepError("liquidation values are only valid at termination")
        elif self.next_state_id is not None:
            raise NStepError("terminal step cannot bootstrap to a next state")
        if abs(self.outstanding_quantity) > 0:
            if self.termination is not TerminationReason.CONTINUE:
                if not self.settlement_resolved:
                    raise NStepError("outstanding position settlement is unresolved")
                if self.liquidation_gross_pnl is None or self.liquidation_fees is None:
                    raise NStepError("terminal outstanding position needs a resolved liquidation mark and fees")
        elif self.liquidation_gross_pnl is not None or self.liquidation_fees is not None:
            raise NStepError("liquidation values cannot be assigned without an outstanding position")
        if self.liquidation_gross_pnl is not None and not math.isfinite(self.liquidation_gross_pnl):
            raise NStepError("liquidation gross P&L must be finite")
        if self.liquidation_fees is not None and (not math.isfinite(self.liquidation_fees)
                                                  or self.liquidation_fees < 0):
            raise NStepError("liquidation fees must be finite and non-negative")
        if (not isinstance(self.source_sha256, str) or len(self.source_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.source_sha256)):
            raise NStepError("source event hash is required")


@dataclass(frozen=True, slots=True)
class NStepTarget:
    target: float
    steps_used: int
    terminal: bool
    gross_rewards: float
    fees: float
    liquidation_gross_pnl: float
    liquidation_fees: float
    bootstrap_value: float
    evidence_sha256: str


def build_n_step_target(steps: tuple[EconomicStep, ...], *, horizon: int,
                        gamma: float, bootstrap_value: float | None = None) -> NStepTarget:
    """Sum discounted after-fee rewards and stop/settle at the original episode boundary."""
    if not isinstance(steps, tuple) or not steps or any(not isinstance(row, EconomicStep) for row in steps):
        raise NStepError("typed nonempty chronological economic steps are required")
    if type(horizon) is not int or horizon < 1:
        raise NStepError("n-step horizon must be a positive integer")
    if len(steps) < horizon and all(row.termination is TerminationReason.CONTINUE for row in steps):
        raise NStepError("a complete n-step horizon or earlier terminal row is required")
    if not math.isfinite(gamma) or not 0 <= gamma <= 1:
        raise NStepError("gamma must be finite and in [0, 1]")
    if len({row.episode_id for row in steps}) != 1:
        raise NStepError("n-step target cannot mix episodes")
    selected = steps[:horizon]
    if any(right.sequence != left.sequence + 1 or left.termination is not TerminationReason.CONTINUE
           or left.next_state_id != right.state_id for left, right in zip(selected, selected[1:])):
        raise NStepError("n-step rows must be contiguous and cannot cross terminal boundaries")
    used: list[EconomicStep] = []
    for row in selected:
        used.append(row)
        if row.termination is not TerminationReason.CONTINUE:
            break
    terminated = used[-1].termination is not TerminationReason.CONTINUE
    if terminated:
        if bootstrap_value is not None:
            raise NStepError("terminal session/contract target cannot bootstrap")
        bootstrap = 0.0
    else:
        if bootstrap_value is None or not math.isfinite(bootstrap_value):
            raise NStepError("nonterminal n-step target requires a finite supported bootstrap value")
        assert bootstrap_value is not None
        bootstrap = float(bootstrap_value)
    gross = 0.0
    fees = 0.0
    liquidation_gross = 0.0
    liquidation_fees = 0.0
    discount = 1.0
    for row in used:
        gross += discount * row.gross_reward
        fees += discount * row.fees
        if row.liquidation_gross_pnl is not None:
            assert row.liquidation_fees is not None
            liquidation_gross += discount * row.liquidation_gross_pnl
            liquidation_fees += discount * float(row.liquidation_fees)
        discount *= gamma
    target = gross - fees + liquidation_gross - liquidation_fees + discount * bootstrap
    if not math.isfinite(target):
        raise NStepError("n-step TD target became non-finite")
    digest = hashlib.sha256(json.dumps({
        "schema": "fb.learning.economic_n_step_target.v1",
        "episode_id": used[0].episode_id,
        "sequence": [row.sequence for row in used],
        "source_hashes": [row.source_sha256 for row in used],
        "horizon": horizon, "gamma": gamma, "terminal": terminated,
        "gross_rewards": gross, "fees": fees,
        "liquidation_gross_pnl": liquidation_gross,
        "liquidation_fees": liquidation_fees, "bootstrap": bootstrap,
        "target": target,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return NStepTarget(target, len(used), terminated, gross, fees,
                       liquidation_gross, liquidation_fees, bootstrap, digest)


__all__ = ["EconomicStep", "NStepError", "NStepTarget", "TerminationReason", "build_n_step_target"]
