"""Fail-closed cross-desk RL research gate over common normalized rewards and cash.

The gate permits research evaluation only. It never authorizes portfolio promotion,
broker execution, or live-capital use.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from financial_brain.portfolio.canonical_ledger import CanonicalPortfolioLedger


class CrossDeskRLGateError(ValueError):
    """Malformed cross-desk reward or accounting evidence."""


class Desk(StrEnum):
    SWING = "SWING"
    INTRADAY = "INTRADAY"
    OPTIONS = "OPTIONS"
    ETF = "ETF"
    MUTUAL_FUND = "MUTUAL_FUND"


_SHA = re.compile(r"^[0-9a-f]{64}$")
_DESKS = frozenset(Desk)


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    if isinstance(value, bool):
        raise CrossDeskRLGateError(f"{field} must be a finite Decimal")
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise CrossDeskRLGateError(f"{field} must be a finite Decimal") from exc
    if not parsed.is_finite():
        raise CrossDeskRLGateError(f"{field} must be a finite Decimal")
    return parsed


@dataclass(frozen=True, slots=True)
class CrossDeskEpisode:
    episode_id: str
    desk: Desk
    gross_pnl_inr: Decimal | str | int
    execution_costs_inr: Decimal | str | int
    risk_penalty_inr: Decimal | str | int
    allocated_risk_capital_inr: Decimal | str | int
    common_ledger_snapshot_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.episode_id, str) or not self.episode_id.strip():
            raise CrossDeskRLGateError("episode_id is required")
        if not isinstance(self.desk, Desk):
            raise CrossDeskRLGateError("desk must use the closed five-desk enum")
        for field in ("gross_pnl_inr", "execution_costs_inr", "risk_penalty_inr",
                      "allocated_risk_capital_inr"):
            parsed = _decimal(getattr(self, field), field)
            if field != "gross_pnl_inr" and parsed < 0:
                raise CrossDeskRLGateError(f"{field} must be nonnegative")
            if field == "allocated_risk_capital_inr" and parsed <= 0:
                raise CrossDeskRLGateError("allocated_risk_capital_inr must be positive")
            object.__setattr__(self, field, parsed)
        if not isinstance(self.common_ledger_snapshot_sha256, str) or not _SHA.fullmatch(
                self.common_ledger_snapshot_sha256):
            raise CrossDeskRLGateError("common_ledger_snapshot_sha256 must be lowercase SHA-256")


def snapshot_digest(snapshot: dict[str, Any]) -> str:
    """Return a deterministic digest for a canonical paper-ledger snapshot."""
    if not isinstance(snapshot, dict):
        raise CrossDeskRLGateError("canonical ledger snapshot must be an object")
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assess_cross_desk_rl_readiness(*, episodes: tuple[CrossDeskEpisode, ...],
                                   ledger: CanonicalPortfolioLedger,
                                   account_id: str, as_of: str) -> dict[str, object]:
    """Validate one common reward scale and reconciled five-desk paper account."""
    if not isinstance(episodes, tuple) or not episodes or any(
            not isinstance(row, CrossDeskEpisode) for row in episodes):
        raise CrossDeskRLGateError("episodes must be a nonempty typed tuple")
    if len({row.episode_id for row in episodes}) != len(episodes):
        raise CrossDeskRLGateError("episode IDs must be unique")
    if not isinstance(ledger, CanonicalPortfolioLedger):
        raise CrossDeskRLGateError("canonical common paper ledger is required")
    if not isinstance(account_id, str) or not account_id.strip():
        raise CrossDeskRLGateError("account_id is required")
    if not isinstance(as_of, str) or not as_of.strip():
        raise CrossDeskRLGateError("as_of must be an ISO timestamp")

    integrity = ledger.integrity_report(account_id)
    snapshot = ledger.snapshot(account_id, as_of=as_of)
    events = ledger.events(account_id, as_of=as_of)
    reasons: list[str] = []
    if integrity["event_count"] == 0 or integrity["invalid_sequences"]:
        reasons.append("COMMON_LEDGER_EMPTY_OR_CORRUPT")
    if not snapshot.get("opening_balance_supplied"):
        reasons.append("COMMON_LEDGER_OPENING_CASH_MISSING")
    if not snapshot.get("projection_complete") or snapshot.get("unresolved_positions"):
        reasons.append("COMMON_LEDGER_PROJECTION_INCOMPLETE")
    cash = snapshot.get("cash")
    if not isinstance(cash, dict) or (cash and set(cash) != {"INR"}):
        reasons.append("COMMON_LEDGER_CURRENCY_MISMATCH")
    position_rows = snapshot.get("positions")
    if not isinstance(position_rows, list) or any(
            not isinstance(row, dict) or row.get("currency") != "INR" for row in position_rows):
        reasons.append("COMMON_LEDGER_POSITION_CURRENCY_MISMATCH")
    observed_sleeves = {row.get("sleeve_id") for row in events if isinstance(row, dict)}
    missing_desks = sorted(desk.value for desk in _DESKS if desk.value not in observed_sleeves)
    if missing_desks:
        reasons.append("COMMON_LEDGER_DESKS_MISSING:" + ",".join(missing_desks))

    snapshot_sha = snapshot_digest(snapshot)
    if any(row.common_ledger_snapshot_sha256 != snapshot_sha for row in episodes):
        reasons.append("EPISODES_NOT_BOUND_TO_COMMON_LEDGER_SNAPSHOT")
    represented = {row.desk for row in episodes}
    if represented != _DESKS:
        reasons.append("REWARD_NORMALIZATION_MUST_COVER_ALL_FIVE_DESKS")

    rewards = []
    for row in episodes:
        gross = _decimal(row.gross_pnl_inr, "gross_pnl_inr")
        costs = _decimal(row.execution_costs_inr, "execution_costs_inr")
        penalty = _decimal(row.risk_penalty_inr, "risk_penalty_inr")
        capital = _decimal(row.allocated_risk_capital_inr, "allocated_risk_capital_inr")
        reward_bps = (gross - costs - penalty) / capital * Decimal(10_000)
        if not reward_bps.is_finite():
            raise CrossDeskRLGateError("normalized reward must be finite")
        rewards.append({"episode_id": row.episode_id, "desk": row.desk.value,
                        "gross_pnl_inr": str(gross), "execution_costs_inr": str(costs),
                        "risk_penalty_inr": str(penalty),
                        "allocated_risk_capital_inr": str(capital),
                        "normalized_after_cost_risk_reward_bps": str(reward_bps)})

    eligible = not reasons
    body: dict[str, object] = {
        "schema": "fb.cross-desk-rl-readiness.v1",
        "status": "ELIGIBLE_FOR_RESEARCH_ONLY" if eligible else "BLOCKED",
        "reasons": reasons, "account_id": account_id, "as_of": as_of,
        "common_ledger_integrity": integrity, "common_ledger_snapshot_sha256": snapshot_sha,
        "reward_unit": "AFTER_COST_RISK_CAPITAL_BPS",
        "reward_formula": "(gross_pnl_inr - execution_costs_inr - risk_penalty_inr) / allocated_risk_capital_inr * 10000",
        "desk_episode_counts": {desk.value: sum(row.desk is desk for row in episodes)
                                for desk in sorted(_DESKS, key=lambda value: value.value)},
        "normalized_rewards": rewards,
        "research_only": True, "strategy_promotion_authorized": False,
        "broker_orders_authorized": False, "live_capital_authorized": False,
    }
    body["decision_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
