"""Explicit financial episode boundaries for ruin, liquidation, and missing data."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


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


def resolve_episode_boundary_from_runner_report(
    report: dict[str, Any], *, starting_equity: float, ruin_equity_floor: float = 0.0,
    scheduled_end: bool = False,
) -> EpisodeBoundary:
    """Resolve a boundary from a digest-verified ForwardSessionRunner close report.

    Complete runner reports must have reconciled cash, inventory and fees. An incomplete
    report is preserved as a data truncation and cannot be used as a terminal reward.
    Forced liquidation is derived only from a runner-produced event that binds its
    risk verdict, close decision, order intent, observed fill, and source-market event.
    A caller cannot set a Boolean to turn an ordinary close into liquidation.
    """
    if not isinstance(report, dict):
        raise EpisodeTerminalError("runner close report object is required")
    digest = report.get("report_sha256")
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    expected = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    if not isinstance(digest, str) or digest != expected:
        raise EpisodeTerminalError("runner close report digest is invalid")
    if report.get("status") not in {"CLOSED", "INCOMPLETE"}:
        raise EpisodeTerminalError("runner report must describe a closed or incomplete paper session")
    raw_liquidations = report.get("forced_liquidation_events", [])
    if not isinstance(raw_liquidations, list):
        raise EpisodeTerminalError("runner forced-liquidation events must be a list")
    liquidation_ids: set[str] = set()
    forced_liquidation = False
    for event in raw_liquidations:
        if not isinstance(event, dict):
            raise EpisodeTerminalError("runner forced-liquidation event must be an object")
        event_digest = event.get("event_sha256")
        event_body = {key: value for key, value in event.items() if key != "event_sha256"}
        expected_event_digest = hashlib.sha256(json.dumps(
            event_body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()
        required_hashes = ("decision_sha256", "risk_verdict_sha256", "policy_sha256",
                           "order_intent_sha256", "fill_receipt_sha256", "source_event_sha256")
        if (event.get("schema") != "fb.forward.forced-liquidation-event.v1"
                or event.get("session_id") != report.get("session_id")
                or not isinstance(event.get("decision_id"), str) or not event["decision_id"]
                or not isinstance(event.get("order_id"), str) or not event["order_id"]
                or not isinstance(event.get("instrument_id"), str) or not event["instrument_id"]
                or type(event.get("filled_quantity")) is not int or event["filled_quantity"] < 1
                or any(not isinstance(event.get(key), str)
                       or len(event[key]) != 64
                       or any(char not in "0123456789abcdef" for char in event[key])
                       for key in required_hashes)
                or not isinstance(event_digest, str) or event_digest != expected_event_digest):
            raise EpisodeTerminalError("runner forced-liquidation event evidence is invalid")
        event_id = event["decision_id"]
        if event_id in liquidation_ids:
            raise EpisodeTerminalError("runner forced-liquidation decision is duplicated")
        liquidation_ids.add(event_id)
        if reconciliation := report.get("day_end_reconciliation"):
            positions = reconciliation.get("positions") if isinstance(reconciliation, dict) else None
            if not isinstance(positions, dict) or positions.get(event["instrument_id"], 0) != 0:
                raise EpisodeTerminalError("runner forced liquidation did not reconcile the instrument flat")
        forced_liquidation = True
    reconciliation = report.get("day_end_reconciliation")
    if not isinstance(reconciliation, dict):
        raise EpisodeTerminalError("runner close report lacks day-end accounting evidence")
    reconciliation_hash = reconciliation.get("reconciliation_sha256")
    reconciliation_body = {key: value for key, value in reconciliation.items()
                           if key != "reconciliation_sha256"}
    expected_reconciliation = hashlib.sha256(json.dumps(
        reconciliation_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    if not isinstance(reconciliation_hash, str) or reconciliation_hash != expected_reconciliation:
        raise EpisodeTerminalError("runner day-end reconciliation digest is invalid")
    try:
        ending_equity = float(reconciliation["marked_equity_inr"])
        cash = float(reconciliation["cash_inr"])
        charges = float(reconciliation["charges_inr"])
    except (KeyError, TypeError, ValueError) as exc:
        raise EpisodeTerminalError("runner close report lacks numeric equity/cash/cost values") from exc
    if any(not math.isfinite(value) for value in (ending_equity, cash, charges)):
        raise EpisodeTerminalError("runner close accounting values must be finite")
    incomplete = report["status"] == "INCOMPLETE"
    flat_cash_day = (reconciliation.get("positions") == {} and cash == ending_equity and charges == 0)
    if not incomplete and (
        reconciliation.get("reconciled") is not True
        or reconciliation.get("cash_reconciled") is not True
        or reconciliation.get("fees_reconciled") is not True
        or reconciliation.get("inventory_reconciled") is not True
        or (reconciliation.get("profitability_eligible") is not True and not flat_cash_day)
        or cash < 0 or charges < 0
    ):
        raise EpisodeTerminalError("complete runner report is not fully reconciled")
    result = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=starting_equity, ending_equity_after_costs=ending_equity,
        ruin_equity_floor=ruin_equity_floor, scheduled_end=scheduled_end,
        forced_liquidation=forced_liquidation, missing_data=incomplete,
    ))
    # Bind the resolved boundary to the exact close and accounting receipts.
    body = {"schema": "fb.learning.runner_episode_boundary.v1",
            "runner_report_sha256": digest,
            "reconciliation_sha256": reconciliation_hash,
            "forced_liquidation_events": [event.get("event_sha256") for event in raw_liquidations],
            "boundary_sha256": result.receipt_sha256,
            "reason": result.reason.value,
            "terminal": result.terminal, "truncated": result.truncated,
            "bootstrap_allowed": result.bootstrap_allowed,
            "ending_equity_after_costs": result.ending_equity,
            "net_episode_return": result.net_episode_return}
    receipt = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return EpisodeBoundary(result.reason, result.terminal, result.truncated,
                          result.bootstrap_allowed, result.ending_equity,
                          result.net_episode_return, result.lost_equity_fraction, receipt)


def terminal_episode_return_target(boundary: EpisodeBoundary) -> float:
    """Return realized terminal net outcome; reject truncation/continuation to prevent hiding loss."""
    if not isinstance(boundary, EpisodeBoundary):
        raise EpisodeTerminalError("typed resolved episode boundary is required")
    if boundary.truncated or not boundary.terminal or boundary.bootstrap_allowed:
        raise EpisodeTerminalError("only fully observed terminal episode outcomes form terminal targets")
    return boundary.net_episode_return


__all__ = ["EpisodeBoundary", "EpisodeBoundaryInput", "EpisodeTerminalError",
           "TerminalReason", "resolve_episode_boundary", "resolve_episode_boundary_from_runner_report",
           "terminal_episode_return_target"]
