"""Counterfactual churn economics using only reconciled realized costs."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class ChurnEconomicsError(ValueError):
    """Churn comparison is unmatched, unreconciled, or hides P&L with a fee."""


def _decimal(value: Decimal | str | int, name: str) -> Decimal:
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ChurnEconomicsError(f"{name} must be decimal") from exc
    if not number.is_finite():
        raise ChurnEconomicsError(f"{name} must be finite")
    return number


@dataclass(frozen=True, slots=True)
class ChurnScenario:
    scenario_id: str
    matched_gross_return: Decimal
    reconciled_posted_cost_return: Decimal
    completed_order_count: int
    ledger_reconciled: bool
    ledger_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_id, str) or not self.scenario_id.strip():
            raise ChurnEconomicsError("scenario ID is required")
        object.__setattr__(self, "matched_gross_return", _decimal(self.matched_gross_return, "gross return"))
        costs = _decimal(self.reconciled_posted_cost_return, "posted cost return")
        if costs < 0:
            raise ChurnEconomicsError("posted cost return must be non-negative")
        object.__setattr__(self, "reconciled_posted_cost_return", costs)
        if type(self.completed_order_count) is not int or self.completed_order_count < 0:
            raise ChurnEconomicsError("completed order count must be a non-negative integer")
        if self.ledger_reconciled is not True:
            raise ChurnEconomicsError("churn economics require reconciled posted ledger costs")
        if (not isinstance(self.ledger_sha256, str) or len(self.ledger_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.ledger_sha256)):
            raise ChurnEconomicsError("ledger SHA-256 is required")

    @property
    def net_return(self) -> Decimal:
        return self.matched_gross_return - self.reconciled_posted_cost_return


@dataclass(frozen=True, slots=True)
class ChurnComparison:
    control_scenario_id: str
    churn_scenario_id: str
    matched_gross_return: Decimal
    control_posted_cost_return: Decimal
    churn_posted_cost_return: Decimal
    control_net_return: Decimal
    churn_net_return: Decimal
    extra_churn_penalty: Decimal
    churn_orders_increased: bool
    costs_make_churn_less_profitable: bool
    control_ledger_sha256: str
    churn_ledger_sha256: str
    comparison_sha256: str


def compare_realized_churn_costs(*, control: ChurnScenario, churn: ChurnScenario,
                                 extra_churn_penalty: Decimal | str | int = 0) -> ChurnComparison:
    """Compare same-market gross return; only posted ledger costs change net P&L.

    A caller cannot supply an additional turnover fee. Gross returns must be
    matched (same market path/decision window), and the more active scenario's
    actual posted costs must be higher for the comparison to demonstrate churn.
    """
    if not isinstance(control, ChurnScenario) or not isinstance(churn, ChurnScenario):
        raise ChurnEconomicsError("typed control and churn scenarios are required")
    penalty = _decimal(extra_churn_penalty, "extra churn penalty")
    if penalty != 0:
        raise ChurnEconomicsError("arbitrary churn penalty must be zero; use reconciled ledger costs")
    if control.scenario_id == churn.scenario_id:
        raise ChurnEconomicsError("control and churn scenarios must be distinct")
    if control.matched_gross_return != churn.matched_gross_return:
        raise ChurnEconomicsError("control and churn scenarios must share matched gross return")
    if churn.completed_order_count <= control.completed_order_count:
        raise ChurnEconomicsError("churn scenario must contain more completed orders than control")
    if churn.reconciled_posted_cost_return <= control.reconciled_posted_cost_return:
        raise ChurnEconomicsError("additional churn must carry higher reconciled posted costs")
    body = {
        "schema": "fb.learning.churn_cost_comparison.v1",
        "control_scenario_id": control.scenario_id, "churn_scenario_id": churn.scenario_id,
        "matched_gross_return": str(control.matched_gross_return),
        "control_posted_cost_return": str(control.reconciled_posted_cost_return),
        "churn_posted_cost_return": str(churn.reconciled_posted_cost_return),
        "control_net_return": str(control.net_return), "churn_net_return": str(churn.net_return),
        "extra_churn_penalty": "0", "control_order_count": control.completed_order_count,
        "churn_order_count": churn.completed_order_count,
        "control_ledger_sha256": control.ledger_sha256, "churn_ledger_sha256": churn.ledger_sha256,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return ChurnComparison(control.scenario_id, churn.scenario_id, control.matched_gross_return,
                           control.reconciled_posted_cost_return, churn.reconciled_posted_cost_return,
                           control.net_return, churn.net_return, Decimal(0), True,
                           churn.net_return < control.net_return,
                           control.ledger_sha256, churn.ledger_sha256, digest)
