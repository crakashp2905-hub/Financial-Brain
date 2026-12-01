"""Per-action reward decomposition tied to a canonical episode P&L receipt."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Mapping

from financial_brain.learning.posted_cost_attribution import ActionCostAttribution
from financial_brain.portfolio.equity_reconciliation import EquityReconciliation


class ActionRewardError(ValueError):
    """Action rewards do not reconcile to the canonical episode book."""


def _money(value: object, field: str) -> Decimal:
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ActionRewardError(f"{field} must be decimal") from exc
    if not amount.is_finite():
        raise ActionRewardError(f"{field} must be finite")
    return amount


@dataclass(frozen=True, slots=True)
class ActionGrossAttribution:
    """Gross P&L assigned to one frozen decision/action from ledger-linked evidence."""

    action_id: str
    gross_pnl_inr: Decimal
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, str) or not self.action_id.strip():
            raise ActionRewardError("action ID is required")
        object.__setattr__(self, "gross_pnl_inr", _money(self.gross_pnl_inr, "gross P&L"))
        _require_sha(self.evidence_sha256, "action evidence hash")


@dataclass(frozen=True, slots=True)
class ActionReward:
    action_id: str
    gross_pnl_inr: Decimal
    posted_costs_inr: Decimal
    net_reward_inr: Decimal
    gross_evidence_sha256: str
    cost_attribution_sha256: str | None


@dataclass(frozen=True, slots=True)
class EpisodeActionRewardReport:
    episode_id: str
    actions: tuple[ActionReward, ...]
    non_action_net_pnl_inr: Decimal
    canonical_net_pnl_inr: Decimal
    reconciled_difference_inr: Decimal
    canonical_report_sha256: str
    report_sha256: str
    reward_eligible: bool


def build_episode_action_rewards(
    *, episode_id: str,
    canonical_report: EquityReconciliation,
    gross_attributions: tuple[ActionGrossAttribution, ...],
    cost_attributions: tuple[ActionCostAttribution, ...],
    non_action_net_pnl_inr: Decimal = Decimal(0),
    tolerance_inr: Decimal = Decimal("0.01"),
) -> EpisodeActionRewardReport:
    """Reconcile additive action rewards to one canonical net-P&L report.

    Costs are carried from the validated posted-cost attribution and subtracted once
    from action gross P&L. ``non_action_net_pnl_inr`` explicitly carries portfolio
    income/adjustments that cannot be assigned to a decision. The sum must equal the
    canonical equity report; callers cannot silently drop unmatched P&L.
    """
    if not isinstance(episode_id, str) or not episode_id.strip():
        raise ActionRewardError("episode ID is required")
    if not isinstance(canonical_report, EquityReconciliation) or canonical_report.reconciled is not True:
        raise ActionRewardError("a reconciled canonical equity report is required")
    _require_sha(canonical_report.report_sha256, "canonical report hash")
    if canonical_report.net_investment_pnl_inr is None:
        raise ActionRewardError("canonical report net P&L is missing")
    if any(not isinstance(row, ActionGrossAttribution) for row in gross_attributions):
        raise ActionRewardError("typed gross action attributions are required")
    if any(not isinstance(row, ActionCostAttribution) for row in cost_attributions):
        raise ActionRewardError("typed posted-cost action attributions are required")
    if len({row.action_id for row in gross_attributions}) != len(gross_attributions):
        raise ActionRewardError("gross attribution action IDs must be unique")
    if len({row.action_id for row in cost_attributions}) != len(cost_attributions):
        raise ActionRewardError("cost attribution action IDs must be unique")

    gross_by_action = {row.action_id: row for row in gross_attributions}
    costs_by_action = {row.action_id: row for row in cost_attributions}
    if set(costs_by_action) - set(gross_by_action):
        raise ActionRewardError("posted costs cannot map to an action without gross attribution")
    tolerance = _money(tolerance_inr, "reconciliation tolerance")
    non_action = _money(non_action_net_pnl_inr, "non-action net P&L")
    if tolerance < 0:
        raise ActionRewardError("reconciliation tolerance must be non-negative")

    actions: list[ActionReward] = []
    for action_id, gross in sorted(gross_by_action.items()):
        costs = costs_by_action.get(action_id)
        cost = _money(costs.posted_costs_inr, "posted action costs") if costs else Decimal(0)
        if cost < 0:
            raise ActionRewardError("posted action costs must be non-negative")
        if costs is not None:
            if costs.equity_costs_applied_once is not True or costs.separate_reward_deduction_inr != 0:
                raise ActionRewardError("posted costs must already be applied once in canonical equity")
            _require_sha(costs.report_sha256, "cost attribution hash")
        actions.append(ActionReward(
            action_id, gross.gross_pnl_inr, cost, gross.gross_pnl_inr - cost,
            gross.evidence_sha256, costs.report_sha256 if costs else None,
        ))

    canonical_net = _money(canonical_report.net_investment_pnl_inr, "canonical net P&L")
    decomposed = sum((row.net_reward_inr for row in actions), Decimal(0)) + non_action
    difference_raw = decomposed - canonical_net
    if abs(difference_raw) > tolerance:
        raise ActionRewardError("action and non-action rewards do not reconcile to canonical episode P&L")
    difference = difference_raw.quantize(Decimal("0.01"))

    body: Mapping[str, object] = {
        "schema": "fb.learning.episode_action_reward.v1",
        "episode_id": episode_id,
        "canonical_report_sha256": canonical_report.report_sha256,
        "actions": [{
            "action_id": row.action_id,
            "gross_pnl_inr": str(row.gross_pnl_inr),
            "posted_costs_inr": str(row.posted_costs_inr),
            "net_reward_inr": str(row.net_reward_inr),
            "gross_evidence_sha256": row.gross_evidence_sha256,
            "cost_attribution_sha256": row.cost_attribution_sha256,
        } for row in actions],
        "non_action_net_pnl_inr": str(non_action),
        "canonical_net_pnl_inr": str(canonical_net),
        "reconciled_difference_inr": str(difference),
        "cost_deduction_policy": "VALIDATED_POSTED_COST_ONCE_PER_ACTION",
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()
    return EpisodeActionRewardReport(episode_id, tuple(actions), non_action, canonical_net,
                                    difference, canonical_report.report_sha256, digest, True)


def _require_sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ActionRewardError(f"{field} must be lowercase SHA-256")


__all__ = ["ActionGrossAttribution", "ActionReward", "ActionRewardError",
           "EpisodeActionRewardReport", "build_episode_action_rewards"]
