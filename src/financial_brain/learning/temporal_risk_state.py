"""Causal, time-varying drawdown and loss-budget features for policy inputs."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Mapping

from .risk_distribution import portfolio_episodes_from_risk_report


class TemporalRiskStateError(ValueError):
    """Invalid chronological equity path or risk-budget configuration."""


@dataclass(frozen=True, slots=True)
class EquitySession:
    sequence: int
    session_date: date
    closing_equity: float
    net_pnl: float


@dataclass(frozen=True, slots=True)
class TemporalRiskObservation:
    sequence: int
    session_date: date
    peak_equity: float
    drawdown_fraction: float
    consecutive_loss_sessions: int
    remaining_risk_budget_fraction: float
    remaining_risk_budget_amount: float


@dataclass(frozen=True, slots=True)
class TemporalRiskStateReport:
    observations: tuple[TemporalRiskObservation, ...]
    risk_budget_fraction_of_peak: float
    source_sha256: str
    report_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def temporal_risk_state_from_risk_report(
    report: dict[str, object], *, risk_budget_fraction_of_peak: float,
) -> TemporalRiskStateReport:
    """Build causal risk features from the canonical reconciled paper-ledger report."""
    episodes = portfolio_episodes_from_risk_report(report)
    evidence = report.get("input_evidence")
    assert isinstance(evidence, list)
    sessions: list[EquitySession] = []
    for sequence, (episode, row) in enumerate(zip(episodes, evidence, strict=True)):
        if not isinstance(row, dict):
            raise TemporalRiskStateError("runner risk-report evidence row is malformed")
        opening = row.get("opening_equity")
        if (isinstance(opening, bool) or not isinstance(opening, (int, float))
                or not math.isfinite(opening) or opening <= 0):
            raise TemporalRiskStateError("runner risk report lacks positive opening equity")
        closing = float(opening) * (1.0 + episode.net_return)
        pnl = closing - float(opening)
        if not math.isfinite(closing) or closing <= 0 or not math.isfinite(pnl):
            raise TemporalRiskStateError("runner risk report implies invalid closing equity or P&L")
        sessions.append(EquitySession(sequence, episode.session_date, closing, pnl))
    return build_temporal_risk_state(tuple(sessions),
                                     risk_budget_fraction_of_peak=risk_budget_fraction_of_peak)


def temporal_risk_policy_state_before(
    base_state: str, state_report: TemporalRiskStateReport, *, decision_date: date,
) -> str:
    """Encode the last completed risk observation strictly before a policy decision date.

    The first date has no prior-close risk state and fails closed. This representation
    can be used as the state key for logged-support tabular policy learners.
    """
    if not isinstance(base_state, str) or not base_state.strip():
        raise TemporalRiskStateError("base policy state is required")
    if not isinstance(state_report, TemporalRiskStateReport) or type(decision_date) is not date:
        raise TemporalRiskStateError("typed risk-state report and decision date are required")
    prior = [row for row in state_report.observations if row.session_date < decision_date]
    if not prior:
        raise TemporalRiskStateError("no completed prior-session risk state is available")
    observation = prior[-1]
    observation_body = {
        "observation_date": observation.session_date.isoformat(),
        "peak_equity": observation.peak_equity,
        "drawdown_fraction": observation.drawdown_fraction,
        "consecutive_loss_sessions": observation.consecutive_loss_sessions,
        "remaining_risk_budget_fraction": observation.remaining_risk_budget_fraction,
        "remaining_risk_budget_amount": observation.remaining_risk_budget_amount,
    }
    observation_hash = hashlib.sha256(json.dumps(
        observation_body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    body: Mapping[str, object] = {
        "schema": "fb.learning.temporal_risk_policy_state.v1",
        "base_state": base_state,
        "risk_observation_sha256": observation_hash,
        **observation_body,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)


def build_temporal_risk_state(sessions: tuple[EquitySession, ...], *,
                              risk_budget_fraction_of_peak: float) -> TemporalRiskStateReport:
    """Build point-in-time features using only the current/past session values."""
    if not isinstance(sessions, tuple) or not sessions:
        raise TemporalRiskStateError("nonempty immutable chronological session tuple is required")
    if (isinstance(risk_budget_fraction_of_peak, bool)
            or not isinstance(risk_budget_fraction_of_peak, (int, float))
            or not math.isfinite(risk_budget_fraction_of_peak)
            or not 0 < risk_budget_fraction_of_peak <= 1):
        raise TemporalRiskStateError("risk-budget fraction must be finite and in (0, 1]")
    previous_date: date | None = None
    peak = 0.0
    loss_streak = 0
    observations: list[TemporalRiskObservation] = []
    for expected, row in enumerate(sessions):
        if not isinstance(row, EquitySession) or type(row.sequence) is not int or row.sequence != expected:
            raise TemporalRiskStateError("session sequence must be contiguous from zero")
        if type(row.session_date) is not date or (previous_date is not None and row.session_date <= previous_date):
            raise TemporalRiskStateError("session dates must be strictly increasing calendar dates")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in (row.closing_equity, row.net_pnl)) or row.closing_equity <= 0:
            raise TemporalRiskStateError("closing equity must be positive and all financial values finite")
        peak = max(peak, row.closing_equity)
        drawdown_amount = max(0.0, peak - row.closing_equity)
        drawdown_fraction = drawdown_amount / peak
        risk_budget_amount = peak * risk_budget_fraction_of_peak
        remaining_amount = max(0.0, risk_budget_amount - drawdown_amount)
        loss_streak = loss_streak + 1 if row.net_pnl < 0 else 0
        observations.append(TemporalRiskObservation(
            row.sequence, row.session_date, peak, drawdown_fraction, loss_streak,
            remaining_amount / risk_budget_amount, remaining_amount,
        ))
        previous_date = row.session_date
    source = [{"sequence": row.sequence, "session_date": row.session_date.isoformat(),
               "closing_equity": row.closing_equity, "net_pnl": row.net_pnl} for row in sessions]
    source_hash = hashlib.sha256(json.dumps(source, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
    body = {"schema": "fb.learning.temporal_risk_state.v1", "source_sha256": source_hash,
            "risk_budget_fraction_of_peak": risk_budget_fraction_of_peak,
            "observations": [{name: getattr(row, name) if name != "session_date"
                              else row.session_date.isoformat()
                              for name in row.__dataclass_fields__} for row in observations],
            "research_only": True, "promotion_authorized": False}
    report_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
    return TemporalRiskStateReport(tuple(observations), float(risk_budget_fraction_of_peak),
                                   source_hash, report_hash)


__all__ = ["EquitySession", "TemporalRiskObservation", "TemporalRiskStateError",
           "TemporalRiskStateReport", "build_temporal_risk_state",
           "temporal_risk_policy_state_before", "temporal_risk_state_from_risk_report"]
