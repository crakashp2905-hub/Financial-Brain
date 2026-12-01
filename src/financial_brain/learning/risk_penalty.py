"""Frozen, diagnostic portfolio risk penalties behind hard policy gates."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from financial_brain.learning.portfolio_policy import (
    PortfolioPolicyDecision,
    PortfolioRiskSnapshot,
)


class RiskPenaltyError(ValueError):
    """A diagnostic risk penalty is unfrozen or bypasses hard policy."""


RISK_METRICS = (
    "drawdown_fraction", "cvar_loss_fraction", "gross_exposure_fraction",
    "net_exposure_fraction", "turnover_fraction", "concentration_fraction",
    "margin_utilization_fraction",
)


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RiskPenaltyError(f"{field} must be decimal") from exc
    if not result.is_finite() or result < 0:
        raise RiskPenaltyError(f"{field} must be finite and non-negative")
    return result


@dataclass(frozen=True, slots=True)
class FrozenRiskPenaltyPolicy:
    policy_id: str
    version: str
    coefficients: tuple[tuple[str, Decimal], ...]
    preregistered_at_utc: str
    policy_sha256: str

    def __post_init__(self) -> None:
        if (not isinstance(self.policy_id, str) or not self.policy_id.strip()
                or not isinstance(self.version, str) or not self.version.strip()):
            raise RiskPenaltyError("risk penalty policy ID and version are required")
        if not isinstance(self.preregistered_at_utc, str) or not self.preregistered_at_utc.strip():
            raise RiskPenaltyError("risk penalty policy must have a preregistration timestamp")
        try:
            registered = datetime.fromisoformat(self.preregistered_at_utc.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RiskPenaltyError("preregistration timestamp must be ISO-8601") from exc
        if registered.tzinfo is None or registered.utcoffset() is None:
            raise RiskPenaltyError("preregistration timestamp must be timezone-aware")
        if (not isinstance(self.policy_sha256, str) or len(self.policy_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.policy_sha256)):
            raise RiskPenaltyError("risk penalty policy SHA-256 is required")
        if not isinstance(self.coefficients, tuple) or not self.coefficients:
            raise RiskPenaltyError("frozen coefficients are required")
        names: set[str] = set()
        normalized: list[tuple[str, Decimal]] = []
        for name, coefficient in self.coefficients:
            if name not in RISK_METRICS or name in names:
                raise RiskPenaltyError("coefficients must uniquely name supported risk metrics")
            names.add(name)
            normalized.append((name, _decimal(coefficient, f"{name} coefficient")))
        object.__setattr__(self, "coefficients", tuple(sorted(normalized)))


@dataclass(frozen=True, slots=True)
class RiskPenaltyResult:
    snapshot_id: str
    policy_id: str
    policy_version: str
    component_penalties: tuple[tuple[str, Decimal], ...]
    total_penalty: Decimal
    hard_gate_passed: bool
    diagnostic_only: bool
    evidence_sha256: str


def compute_risk_penalty(*, policy: FrozenRiskPenaltyPolicy, snapshot: PortfolioRiskSnapshot,
                         hard_gate: PortfolioPolicyDecision) -> RiskPenaltyResult:
    """Calculate a frozen diagnostic only after the matching hard gate passes."""
    if not isinstance(policy, FrozenRiskPenaltyPolicy):
        raise RiskPenaltyError("frozen risk penalty policy required")
    if not isinstance(snapshot, PortfolioRiskSnapshot) or not isinstance(hard_gate, PortfolioPolicyDecision):
        raise RiskPenaltyError("typed risk snapshot and hard policy decision are required")
    if hard_gate.snapshot_id != snapshot.snapshot_id:
        raise RiskPenaltyError("hard gate and penalty must reference the same portfolio snapshot")
    if not hard_gate.reward_eligible:
        raise RiskPenaltyError("hard constraint failure or missing metric cannot be offset by a soft penalty")
    values = {metric: getattr(snapshot, metric) for metric in RISK_METRICS}
    components: list[tuple[str, Decimal]] = []
    for name, coefficient in policy.coefficients:
        value = values[name]
        if value is None:
            raise RiskPenaltyError(f"risk metric {name} is missing")
        components.append((name, value * coefficient))
    total = sum((amount for _, amount in components), Decimal(0))
    body = {
        "schema": "fb.learning.risk_penalty.v1",
        "snapshot_id": snapshot.snapshot_id,
        "snapshot_sha256": snapshot.evidence_sha256,
        "hard_gate_sha256": hard_gate.decision_sha256,
        "policy_id": policy.policy_id,
        "policy_version": policy.version,
        "policy_sha256": policy.policy_sha256,
        "coefficients": {name: str(value) for name, value in policy.coefficients},
        "component_penalties": {name: str(value) for name, value in components},
        "total_penalty": str(total),
        "hard_gate_passed": True,
        "diagnostic_only": True,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return RiskPenaltyResult(snapshot.snapshot_id, policy.policy_id, policy.version,
                             tuple(components), total, True, True, digest)
