"""Reconcile posted ledger costs to learning actions without double deduction."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


class PostedCostAttributionError(ValueError):
    """Posted fees do not reconcile to canonical accounting or a frozen action."""


FEE_COMPONENTS = ("brokerage", "stt", "exchange", "sebi", "stamp", "gst", "dp", "impact")


def _amount(value: object, field: str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PostedCostAttributionError(f"{field} must be decimal") from exc
    if not amount.is_finite() or amount < 0:
        raise PostedCostAttributionError(f"{field} must be finite and non-negative")
    return amount


@dataclass(frozen=True, slots=True)
class ActionCostAttribution:
    action_id: str
    order_ids: tuple[str, ...]
    posted_costs_inr: Decimal
    fee_components_inr: Mapping[str, Decimal]
    price_effects_embedded_in_equity: tuple[str, ...]
    separate_reward_deduction_inr: Decimal
    equity_costs_applied_once: bool
    report_sha256: str


def attribute_posted_costs_once(*, accounting_report: Mapping[str, Any],
                                order_to_action: Mapping[str, str],
                                receipts_by_order: Mapping[str, Mapping[str, Any]]) -> tuple[ActionCostAttribution, ...]:
    """Check fee-component totals per action and reserve separate deduction at zero.

    ``accounting_report`` is the canonical paper OMS/ledger rebuild. Realized equity
    already includes posted charges and actual simulated fill prices. This function
    returns cost attribution, not another P&L subtraction.
    """
    if (accounting_report.get("status") != "RECONCILED_NET"
            or accounting_report.get("net_pnl_eligible") is not True
            or accounting_report.get("ledger_balanced") is not True
            or accounting_report.get("cash_reconciled") is not True
            or accounting_report.get("errors") != []):
        raise PostedCostAttributionError("canonical net-cost ledger must be reconciled")
    cost_rows = accounting_report.get("cost_line_items")
    if not isinstance(cost_rows, list):
        raise PostedCostAttributionError("canonical cost line items are missing")
    costed_ids = accounting_report.get("costed_fill_orders")
    if not isinstance(costed_ids, list) or len(set(costed_ids)) != len(costed_ids):
        raise PostedCostAttributionError("costed fill order IDs must be explicit and unique")
    if set(order_to_action) != set(costed_ids):
        raise PostedCostAttributionError("every and only costed fill orders must map to a learning action")
    if any(not isinstance(action, str) or not action.strip() for action in order_to_action.values()):
        raise PostedCostAttributionError("learning action IDs must be non-empty")

    by_action: dict[str, dict[str, Any]] = {}
    seen_orders: set[str] = set()
    report_charges = _amount(accounting_report.get("charges_inr"), "ledger charges")
    row_total = Decimal(0)
    for row in cost_rows:
        if not isinstance(row, dict):
            raise PostedCostAttributionError("cost row must be an object")
        order_id = row.get("order_id")
        action_id = order_to_action.get(str(order_id))
        if not isinstance(order_id, str) or order_id in seen_orders or action_id is None:
            raise PostedCostAttributionError("cost rows must map one-to-one to frozen order/action identities")
        seen_orders.add(order_id)
        charge = _amount(row.get("charges_inr"), f"charges {order_id}")
        items = row.get("cost_items")
        if not isinstance(items, list) or not items:
            raise PostedCostAttributionError(f"{order_id}: itemized posted costs are required")
        item_total = Decimal(0)
        bucket = by_action.setdefault(action_id, {"orders": [], "total": Decimal(0),
                                                   "components": {name: Decimal(0) for name in FEE_COMPONENTS}})
        for item in items:
            if not isinstance(item, dict) or item.get("order_id") != order_id:
                raise PostedCostAttributionError(f"{order_id}: cost line identity mismatch")
            total = _amount(item.get("total"), f"{order_id} line total")
            item_total += total
            if item.get("type") == "SIMULATED_ADVERSE_SELECTION":
                bucket["components"]["adverse_selection"] = bucket["components"].get(
                    "adverse_selection", Decimal(0)) + total
            else:
                for component in FEE_COMPONENTS:
                    bucket["components"][component] += _amount(item.get(component, 0),
                                                                f"{order_id} {component}")
                if sum((_amount(item.get(name, 0), f"{order_id} {name}") for name in FEE_COMPONENTS),
                       Decimal(0)) != total:
                    raise PostedCostAttributionError(f"{order_id}: fee components do not sum to line total")
        if item_total != charge:
            raise PostedCostAttributionError(f"{order_id}: itemized costs differ from posted ledger charge")
        receipt = receipts_by_order.get(order_id)
        if not isinstance(receipt, Mapping) or receipt.get("order_id") != order_id:
            raise PostedCostAttributionError(f"{order_id}: simulated receipt is missing")
        if (not isinstance(receipt.get("quote_provenance"), dict)
                or not receipt.get("quote_provenance", {}).get("event_sha256")
                or receipt.get("simulator_invariants", {}).get("status") != "PASS"):
            raise PostedCostAttributionError(f"{order_id}: fill price lacks validated quote execution evidence")
        effects = bucket.setdefault("price_effects", set())
        effects.update(("SPREAD_AND_EXECUTION_PRICE", "ADVERSE_SLIPPAGE_IN_FILL_PRICE"))
        if receipt.get("visible_depth_fills"):
            effects.add("VISIBLE_DEPTH_PRICE_WALK_NOT_CALIBRATED_MARKET_IMPACT")
        bucket["orders"].append(order_id)
        bucket["total"] += charge
        row_total += charge

    if seen_orders != set(costed_ids) or row_total != report_charges:
        raise PostedCostAttributionError("action-attributed costs do not reconcile to all posted ledger charges")
    results: list[ActionCostAttribution] = []
    for action_id, bucket in sorted(by_action.items()):
        body = {
            "action_id": action_id, "order_ids": sorted(bucket["orders"]),
            "posted_costs_inr": str(bucket["total"]),
            "fee_components_inr": {name: str(value) for name, value in sorted(bucket["components"].items())},
            "price_effects_embedded_in_equity": sorted(bucket["price_effects"]),
            "separate_reward_deduction_inr": "0",
            "ledger_sha256": accounting_report.get("ledger_sha256"),
        }
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        results.append(ActionCostAttribution(
            action_id, tuple(sorted(bucket["orders"])), bucket["total"],
            dict(bucket["components"]), tuple(sorted(bucket["price_effects"])), Decimal(0), True, digest))
    return tuple(results)
