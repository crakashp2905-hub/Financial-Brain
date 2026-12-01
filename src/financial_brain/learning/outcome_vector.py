"""Typed, auditable outcome metrics kept separate for learning and review."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class OutcomeVectorError(ValueError):
    """Outcome metrics are incomplete, inconsistent, or weakly evidenced."""


def _decimal(value: Decimal | str | int, name: str) -> Decimal:
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise OutcomeVectorError(f"{name} must be decimal") from exc
    if not number.is_finite():
        raise OutcomeVectorError(f"{name} must be finite")
    return number


@dataclass(frozen=True, slots=True)
class LearningOutcomeVector:
    """Separate economics, risk diagnostics, constraints, and uncertainty.

    Returns use a common flow-adjusted denominator. Costs reconcile gross to
    net; alpha is net return less the matched benchmark. Hard violations are
    not converted to a compensable reward. Confidence is an externally
    estimated lower-bound probability, never inferred from the point return.
    """

    window_id: str
    gross_return: Decimal
    posted_and_execution_cost_return: Decimal
    net_return: Decimal
    matched_benchmark_return: Decimal
    downside_utility: Decimal
    constraint_violation_ids: tuple[str, ...]
    estimation_confidence: Decimal
    accounting_reconciled: bool
    benchmark_matched: bool
    external_flows_adjusted: bool
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.window_id, str) or not self.window_id.strip():
            raise OutcomeVectorError("window ID is required")
        for name in ("gross_return", "posted_and_execution_cost_return", "net_return",
                     "matched_benchmark_return", "downside_utility", "estimation_confidence"):
            object.__setattr__(self, name, _decimal(getattr(self, name), name))
        if self.posted_and_execution_cost_return < 0:
            raise OutcomeVectorError("cost return must be a non-negative deduction")
        if self.gross_return - self.posted_and_execution_cost_return != self.net_return:
            raise OutcomeVectorError("gross return less costs must equal net return exactly")
        if not Decimal(0) <= self.estimation_confidence <= Decimal(1):
            raise OutcomeVectorError("estimation confidence must be in [0, 1]")
        if not isinstance(self.constraint_violation_ids, tuple) or any(
            not isinstance(value, str) or not value.strip() for value in self.constraint_violation_ids
        ):
            raise OutcomeVectorError("constraint violations must be explicit non-empty IDs")
        if len(set(self.constraint_violation_ids)) != len(self.constraint_violation_ids):
            raise OutcomeVectorError("constraint violation IDs must be unique")
        if self.accounting_reconciled is not True:
            raise OutcomeVectorError("outcome vector requires reconciled accounting")
        if self.benchmark_matched is not True:
            raise OutcomeVectorError("outcome vector requires a matched benchmark")
        if self.external_flows_adjusted is not True:
            raise OutcomeVectorError("outcome vector requires flow-adjusted returns")
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.evidence_sha256)):
            raise OutcomeVectorError("evidence SHA-256 is required")

    @property
    def net_alpha(self) -> Decimal:
        return self.net_return - self.matched_benchmark_return

    @property
    def hard_constraints_pass(self) -> bool:
        return not self.constraint_violation_ids

    def as_record(self) -> dict[str, str | bool | tuple[str, ...]]:
        body: dict[str, str | bool | tuple[str, ...]] = {
            "schema": "fb.learning.outcome_vector.v1",
            "window_id": self.window_id,
            "gross_return": str(self.gross_return),
            "posted_and_execution_cost_return": str(self.posted_and_execution_cost_return),
            "net_return": str(self.net_return),
            "matched_benchmark_return": str(self.matched_benchmark_return),
            "net_alpha": str(self.net_alpha),
            "downside_utility": str(self.downside_utility),
            "constraint_violation_ids": self.constraint_violation_ids,
            "hard_constraints_pass": self.hard_constraints_pass,
            "estimation_confidence": str(self.estimation_confidence),
            "evidence_sha256": self.evidence_sha256,
        }
        body["record_sha256"] = hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()
        return body
