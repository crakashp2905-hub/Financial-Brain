"""Keep benchmark excess and risk utility as distinct learning objectives."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class BenchmarkObjectiveError(ValueError):
    """Objective inputs are ambiguous or apply a benchmark/risk term twice."""


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BenchmarkObjectiveError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise BenchmarkObjectiveError(f"{field} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class BenchmarkObjective:
    """One window's economic return and explicitly separated objective values.

    Portfolio and benchmark returns must use the same window and compatible
    capital/flow treatment. Risk penalty is diagnostic utility, never economic
    alpha. ``selection_objective`` is deliberately not synthesized here.
    """

    window_id: str
    portfolio_net_return: Decimal
    matched_benchmark_return: Decimal
    risk_penalty: Decimal
    portfolio_return_is_net: bool
    benchmark_return_is_matched: bool
    benchmark_already_deducted: bool = False
    risk_penalty_already_embedded: bool = False
    evidence_sha256: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.window_id, str) or not self.window_id.strip():
            raise BenchmarkObjectiveError("window ID is required")
        for field in ("portfolio_net_return", "matched_benchmark_return", "risk_penalty"):
            object.__setattr__(self, field, _decimal(getattr(self, field), field))
        if self.portfolio_return_is_net is not True:
            raise BenchmarkObjectiveError("economic alpha requires an after-cost net portfolio return")
        if self.benchmark_return_is_matched is not True:
            raise BenchmarkObjectiveError("benchmark must be matched to the same window and flow convention")
        if self.benchmark_already_deducted:
            raise BenchmarkObjectiveError("benchmark excess cannot be deducted from a pre-adjusted portfolio return")
        if self.risk_penalty_already_embedded:
            raise BenchmarkObjectiveError("risk penalty cannot be applied again when embedded in the return")
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.evidence_sha256)):
            raise BenchmarkObjectiveError("evidence SHA-256 is required")

    @property
    def net_alpha(self) -> Decimal:
        """After-cost economic excess return, before any risk utility penalty."""
        return self.portfolio_net_return - self.matched_benchmark_return

    @property
    def risk_adjusted_utility(self) -> Decimal:
        """Diagnostic utility; risk penalty is subtracted exactly once."""
        return self.net_alpha - self.risk_penalty

    def as_record(self) -> dict[str, str | bool]:
        body: dict[str, str | bool] = {
            "schema": "fb.learning.benchmark_objective.v1",
            "window_id": self.window_id,
            "portfolio_net_return": str(self.portfolio_net_return),
            "matched_benchmark_return": str(self.matched_benchmark_return),
            "net_alpha": str(self.net_alpha),
            "risk_penalty": str(self.risk_penalty),
            "risk_adjusted_utility": str(self.risk_adjusted_utility),
            "benchmark_excess_deducted_once": True,
            "risk_penalty_applied_once": True,
            "evidence_sha256": self.evidence_sha256,
        }
        body["record_sha256"] = hashlib.sha256(json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()
        return body
