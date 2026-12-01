"""Paired whole-portfolio policy evaluation on fully observed sessions.

This module summarizes measured outcomes. It does not manufacture outcomes for
actions that were not executed, simulate fills, or certify a policy as profitable.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from financial_brain.learning.session_returns import (
    SessionReturnError,
    SessionReturnObservation,
    build_session_return_series,
)
from financial_brain.learning.trajectory import TransitionEvidence


class PolicyImprovementError(ValueError):
    """Invalid policy identity or incomplete paired portfolio evidence."""


class OutcomeScope(StrEnum):
    PROSPECTIVELY_OBSERVED = "PROSPECTIVELY_OBSERVED"
    LOCAL_PAPER = "LOCAL_PAPER"
    HISTORICAL_REPLAY = "HISTORICAL_REPLAY"
    SIMULATOR = "SIMULATOR"
    FIXTURE = "FIXTURE"


@dataclass(frozen=True, slots=True)
class PolicySessionOutcome:
    """One policy's reconciled whole-book result for one scheduled exchange session."""

    session_id: str
    net_return: Decimal
    evidence_sha256: str
    evidence: TransitionEvidence

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise PolicyImprovementError("session ID is required")
        value = self.net_return if isinstance(self.net_return, Decimal) else Decimal(str(self.net_return))
        if not value.is_finite() or value <= -1:
            raise PolicyImprovementError("whole-session portfolio return must be finite and above -100%")
        object.__setattr__(self, "net_return", value)
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.evidence_sha256)):
            raise PolicyImprovementError("session outcome evidence must be lowercase SHA-256")
        if not isinstance(self.evidence, TransitionEvidence):
            raise PolicyImprovementError("typed outcome evidence class is required")


@dataclass(frozen=True, slots=True)
class PolicyImprovementReport:
    candidate_policy_sha256: str
    incumbent_policy_sha256: str
    sessions: int
    candidate_compounded_net_return: Decimal
    incumbent_compounded_net_return: Decimal
    paired_mean_return_difference: Decimal
    paired_positive_session_fraction: Decimal
    candidate_scope: OutcomeScope
    incumbent_scope: OutcomeScope
    economic_improvement_observed: bool
    deployment_eligible: bool
    result_sha256: str


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(ch not in "0123456789abcdef" for ch in value)):
        raise PolicyImprovementError(f"{name} must be lowercase SHA-256")


def _scope(rows: tuple[PolicySessionOutcome, ...]) -> OutcomeScope:
    evidence = {row.evidence for row in rows}
    if evidence and evidence <= {TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                                 TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD}:
        return OutcomeScope.PROSPECTIVELY_OBSERVED
    if evidence <= {TransitionEvidence.LOCAL_PAPER}:
        return OutcomeScope.LOCAL_PAPER
    if evidence <= {TransitionEvidence.HISTORICAL_REPLAY}:
        return OutcomeScope.HISTORICAL_REPLAY
    if evidence <= {TransitionEvidence.SYNTHETIC_STRESS}:
        return OutcomeScope.SIMULATOR
    if evidence <= {TransitionEvidence.DETERMINISTIC_FIXTURE}:
        return OutcomeScope.FIXTURE
    # Mixed evidence is deliberately kept in the weakest non-live class.
    if evidence & {TransitionEvidence.DETERMINISTIC_FIXTURE, TransitionEvidence.SYNTHETIC_STRESS}:
        return OutcomeScope.FIXTURE if evidence == {TransitionEvidence.DETERMINISTIC_FIXTURE} else OutcomeScope.SIMULATOR
    if evidence & {TransitionEvidence.HISTORICAL_REPLAY}:
        return OutcomeScope.HISTORICAL_REPLAY
    return OutcomeScope.PROSPECTIVELY_OBSERVED


def evaluate_paired_policy_portfolio(*, expected_sessions: tuple[str, ...],
                                     candidate: tuple[PolicySessionOutcome, ...],
                                     incumbent: tuple[PolicySessionOutcome, ...],
                                     candidate_policy_sha256: str,
                                     incumbent_policy_sha256: str) -> PolicyImprovementReport:
    """Compare complete paired portfolio returns; keep replay distinct from forward evidence.

    Each input row must represent the reconciled net return of the entire virtual
    account for that session, including costs, cash/no-trade days, and realized and
    unrealized P&L. Missing sessions invalidate the comparison; they are never zeroed.
    """
    _sha(candidate_policy_sha256, "candidate policy hash")
    _sha(incumbent_policy_sha256, "incumbent policy hash")
    if candidate_policy_sha256 == incumbent_policy_sha256:
        raise PolicyImprovementError("candidate and incumbent must have distinct frozen policy hashes")
    if not isinstance(candidate, tuple) or not isinstance(incumbent, tuple):
        raise PolicyImprovementError("candidate and incumbent outcomes must be ordered tuples")
    if any(not isinstance(row, PolicySessionOutcome) for row in (*candidate, *incumbent)):
        raise PolicyImprovementError("typed whole-session outcomes are required")
    if tuple(row.session_id for row in candidate) != expected_sessions:
        raise PolicyImprovementError("candidate must cover every expected session in order")
    if tuple(row.session_id for row in incumbent) != expected_sessions:
        raise PolicyImprovementError("incumbent must cover every expected session in order")
    if not expected_sessions or len(set(expected_sessions)) != len(expected_sessions):
        raise PolicyImprovementError("unique scheduled sessions are required")

    candidate_scope, incumbent_scope = _scope(candidate), _scope(incumbent)
    allowed = {OutcomeScope.PROSPECTIVELY_OBSERVED, OutcomeScope.LOCAL_PAPER, OutcomeScope.HISTORICAL_REPLAY,
               OutcomeScope.SIMULATOR, OutcomeScope.FIXTURE}
    if candidate_scope not in allowed or incumbent_scope not in allowed:
        raise PolicyImprovementError("unrecognized evidence scope")
    try:
        candidate_series = build_session_return_series(
            expected_sessions=expected_sessions,
            observations=tuple(SessionReturnObservation(row.session_id, _activity(row.net_return),
                                                         row.net_return, row.evidence_sha256)
                               for row in candidate),
        )
        incumbent_series = build_session_return_series(
            expected_sessions=expected_sessions,
            observations=tuple(SessionReturnObservation(row.session_id, _activity(row.net_return),
                                                         row.net_return, row.evidence_sha256)
                               for row in incumbent),
        )
    except SessionReturnError as exc:
        raise PolicyImprovementError(str(exc)) from exc

    differences = tuple(a.net_return - b.net_return for a, b in zip(candidate, incumbent, strict=True))
    mean_difference = sum(differences, Decimal(0)) / Decimal(len(differences))
    positive_fraction = Decimal(sum(value > 0 for value in differences)) / Decimal(len(differences))
    # This is a descriptive result, not statistical proof or deployment authorization.
    forward = (candidate_scope is OutcomeScope.PROSPECTIVELY_OBSERVED
               and incumbent_scope is OutcomeScope.PROSPECTIVELY_OBSERVED)
    observed = forward and mean_difference > 0
    body = {
        "schema": "fb.learning.paired_policy_portfolio_improvement.v1",
        "candidate_policy_sha256": candidate_policy_sha256,
        "incumbent_policy_sha256": incumbent_policy_sha256,
        "session_ids": list(expected_sessions),
        "candidate_returns": [str(row.net_return) for row in candidate],
        "incumbent_returns": [str(row.net_return) for row in incumbent],
        "candidate_evidence": [row.evidence.value for row in candidate],
        "incumbent_evidence": [row.evidence.value for row in incumbent],
        "candidate_compounded_net_return": str(candidate_series.compounded_net_return),
        "incumbent_compounded_net_return": str(incumbent_series.compounded_net_return),
        "paired_mean_return_difference": str(mean_difference),
        "paired_positive_session_fraction": str(positive_fraction),
        "candidate_scope": candidate_scope.value,
        "incumbent_scope": incumbent_scope.value,
        "economic_improvement_observed": observed,
        "deployment_eligible": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    return PolicyImprovementReport(
        candidate_policy_sha256, incumbent_policy_sha256, len(expected_sessions),
        candidate_series.compounded_net_return, incumbent_series.compounded_net_return,
        mean_difference, positive_fraction, candidate_scope, incumbent_scope,
        observed, False, digest,
    )


def _activity(value: Decimal):
    from financial_brain.learning.session_returns import SessionActivity
    return SessionActivity.CASH_NO_TRADE if value == 0 else SessionActivity.TRADED


__all__ = ["OutcomeScope", "PolicyImprovementError", "PolicyImprovementReport",
           "PolicySessionOutcome", "evaluate_paired_policy_portfolio"]
