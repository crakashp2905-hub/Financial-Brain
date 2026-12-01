"""Immutable, provenance-bound transition rows for offline-learning datasets.

This module defines and validates data contracts only. It does not infer propensities,
create actions/fills, authorize training, or claim that replay outcomes are observed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import StrEnum
from pathlib import Path
import tempfile
from types import MappingProxyType
from typing import Any

from financial_brain.forward_edge.data_permissions import DataPermission, DataUse
from financial_brain.forward_edge.quote_archive import QuoteHistoryCoverage

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class TrajectoryError(ValueError):
    """Trajectory identity, timing, support or provenance is invalid."""


class PropensityStatus(StrEnum):
    KNOWN = "KNOWN"
    UNAVAILABLE = "PROPENSITY_UNAVAILABLE"


class TransitionEvidence(StrEnum):
    HISTORICAL_REPLAY = "HISTORICAL_REPLAY"
    SYNTHETIC_STRESS = "SYNTHETIC_STRESS"
    DETERMINISTIC_FIXTURE = "DETERMINISTIC_FIXTURE"
    LOCAL_PAPER = "LOCAL_PAPER"
    PROSPECTIVELY_OBSERVED_SESSION = "PROSPECTIVELY_OBSERVED_SESSION"
    INDEPENDENTLY_ATTESTED_FORWARD = "INDEPENDENTLY_ATTESTED_FORWARD"


class RewardHorizonUnit(StrEnum):
    BAR = "BAR"
    EXCHANGE_SESSION = "EXCHANGE_SESSION"


@dataclass(frozen=True, slots=True)
class RewardHorizonSpec:
    """Frozen arm-specific minimum maturity contract for one reward label."""

    horizon_id: str
    unit: RewardHorizonUnit
    minimum_elapsed_units: int
    minimum_delay_seconds: int
    resolution_event: str

    def __post_init__(self) -> None:
        if not isinstance(self.horizon_id, str) or not self.horizon_id.strip():
            raise TrajectoryError("reward horizon ID is required")
        if not isinstance(self.unit, RewardHorizonUnit):
            raise TrajectoryError("reward horizon unit must be explicit")
        if (type(self.minimum_elapsed_units) is not int or self.minimum_elapsed_units < 1
                or type(self.minimum_delay_seconds) is not int or self.minimum_delay_seconds < 1):
            raise TrajectoryError("reward horizon minimum units and delay must be positive integers")
        if not isinstance(self.resolution_event, str) or not self.resolution_event.strip():
            raise TrajectoryError("reward resolution event is required")


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise TrajectoryError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _hash(value: str, name: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise TrajectoryError(f"{name} must be a lowercase SHA-256")
    return value


def _canonical(value: Any) -> Any:
    if isinstance(value, datetime):
        return _aware(value, "timestamp").isoformat()
    if isinstance(value, Mapping):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list)):
        return [_canonical(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise TrajectoryError("state/provenance values must be finite")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TrajectoryError(f"unsupported canonical value type: {type(value).__name__}")


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@dataclass(frozen=True, slots=True)
class EpisodeKey:
    dataset_version: str
    instrument_id: str
    session_id: str
    strategy_id: str
    behavior_policy_version: str
    account_id: str
    episode_id: str

    def __post_init__(self) -> None:
        if any(not isinstance(v, str) or not v.strip() for v in (
            self.dataset_version, self.instrument_id, self.session_id, self.strategy_id,
            self.behavior_policy_version, self.account_id, self.episode_id,
        )):
            raise TrajectoryError("all episode identity fields are required")


@dataclass(frozen=True, slots=True)
class Transition:
    episode: EpisodeKey
    decision_id: str
    action_decision_ts: datetime
    state_available_at: datetime
    first_eligible_fill_ts: datetime
    state: dict[str, Any]
    eligible_actions: tuple[str, ...]
    chosen_action: str
    propensity_status: PropensityStatus
    action_probability: float | None
    outcome_status: str
    fill: dict[str, Any] | None
    reward: float | None
    next_state: dict[str, Any] | None
    next_state_available_at: datetime | None
    done: bool
    evidence: TransitionEvidence
    provenance_sha256: str
    source_event_sha256: str
    rejected_reason_codes: tuple[str, ...] = ()
    row_sha256: str = ""
    reward_horizon: RewardHorizonSpec | None = None
    reward_elapsed_units: int | None = None
    reward_resolution_event: str | None = None
    reward_matured_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.episode, EpisodeKey) or not self.decision_id.strip():
            raise TrajectoryError("typed episode and decision identity are required")
        decision = _aware(self.action_decision_ts, "action_decision_ts")
        state_available = _aware(self.state_available_at, "state_available_at")
        fill = _aware(self.first_eligible_fill_ts, "first_eligible_fill_ts")
        if state_available > decision:
            raise TrajectoryError("state cannot be available after the action decision")
        if fill <= decision:
            raise TrajectoryError("first eligible fill must follow the action decision")
        if not self.eligible_actions or any(not x.strip() for x in self.eligible_actions):
            raise TrajectoryError("eligible action support set is required")
        if len(self.eligible_actions) != len(set(self.eligible_actions)):
            raise TrajectoryError("eligible actions must be unique")
        if not self.chosen_action.strip():
            raise TrajectoryError("chosen_action is required, including explicit NO_TRADE")
        if self.outcome_status in {"REJECTED", "NO_TRADE", "ABSTAINED"}:
            if self.chosen_action not in self.eligible_actions:
                raise TrajectoryError("rejected/abstained action must be present in the eligible support set")
            if not self.rejected_reason_codes and self.chosen_action != "NO_TRADE":
                raise TrajectoryError("rejected or abstained actions require reason codes")
        elif self.chosen_action not in self.eligible_actions:
            raise TrajectoryError("chosen action is outside behavior-policy support")
        if not isinstance(self.propensity_status, PropensityStatus):
            raise TrajectoryError("propensity_status must be explicit")
        if self.propensity_status is PropensityStatus.KNOWN:
            if (self.action_probability is None or not math.isfinite(self.action_probability)
                    or not 0 < self.action_probability <= 1):
                raise TrajectoryError("known action propensity must be in (0, 1]")
        elif self.action_probability is not None:
            raise TrajectoryError("unavailable propensity cannot carry a fabricated probability")
        if self.reward is not None and not math.isfinite(self.reward):
            raise TrajectoryError("reward must be finite when resolved")
        if (self.reward is None) != (self.next_state is None):
            raise TrajectoryError("unresolved reward and next state must both be absent")
        next_state_available = (None if self.next_state_available_at is None else
                                _aware(self.next_state_available_at, "next_state_available_at"))
        if (self.next_state is None) != (next_state_available is None):
            raise TrajectoryError("next-state availability clock must match next-state resolution")
        if next_state_available is not None and next_state_available < fill:
            raise TrajectoryError("next state cannot be available before the first eligible fill clock")
        matured_at = (None if self.reward_matured_at is None else
                      _aware(self.reward_matured_at, "reward_matured_at"))
        maturity_values = (self.reward_elapsed_units, self.reward_resolution_event, matured_at)
        if self.reward_horizon is None:
            if any(value is not None for value in maturity_values):
                raise TrajectoryError("reward maturity fields require a frozen reward horizon")
        else:
            if not isinstance(self.reward_horizon, RewardHorizonSpec):
                raise TrajectoryError("reward_horizon must be a typed frozen specification")
            if self.reward is None:
                if any(value is not None for value in maturity_values):
                    raise TrajectoryError("unresolved reward cannot have maturity observations")
            else:
                if (type(self.reward_elapsed_units) is not int
                        or self.reward_elapsed_units < self.reward_horizon.minimum_elapsed_units):
                    raise TrajectoryError("resolved reward is below its frozen horizon units")
                if self.reward_resolution_event != self.reward_horizon.resolution_event:
                    raise TrajectoryError("reward resolution event differs from its frozen horizon")
                if matured_at is None or matured_at < decision or matured_at < fill:
                    raise TrajectoryError("reward maturity must follow decision and eligible fill")
                if (matured_at - decision).total_seconds() < self.reward_horizon.minimum_delay_seconds:
                    raise TrajectoryError("reward matured before its frozen minimum delay")
                if next_state_available is None or next_state_available < matured_at:
                    raise TrajectoryError("next state cannot become available before reward maturity")
        if self.done and self.reward is None:
            raise TrajectoryError("terminal transition needs a resolved reward")
        if self.fill is not None and self.outcome_status in {"NO_TRADE", "REJECTED", "ABSTAINED", "PENDING", "UNKNOWN"}:
            raise TrajectoryError("non-executed or unresolved transition cannot contain a fill")
        if self.evidence is TransitionEvidence.HISTORICAL_REPLAY and self.outcome_status == "OBSERVED_FILL":
            raise TrajectoryError("historical replay fill cannot be labeled observed")
        if self.evidence in {TransitionEvidence.DETERMINISTIC_FIXTURE,
                             TransitionEvidence.SYNTHETIC_STRESS} and self.outcome_status == "OBSERVED_FILL":
            raise TrajectoryError("fixture/stress fill cannot be labeled observed")
        for value, name in ((self.provenance_sha256, "provenance_sha256"),
                            (self.source_event_sha256, "source_event_sha256")):
            _hash(value, name)
        if not isinstance(self.evidence, TransitionEvidence):
            raise TrajectoryError("evidence class must be explicit")
        object.__setattr__(self, "action_decision_ts", decision)
        object.__setattr__(self, "state_available_at", state_available)
        object.__setattr__(self, "first_eligible_fill_ts", fill)
        object.__setattr__(self, "next_state_available_at", next_state_available)
        object.__setattr__(self, "reward_matured_at", matured_at)
        # Freeze a canonical JSON-compatible snapshot so callers cannot mutate state after hashing.
        state = _freeze(_canonical(self.state))
        next_state = _freeze(_canonical(self.next_state)) if self.next_state is not None else None
        execution = _freeze(_canonical(self.fill)) if self.fill is not None else None
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "next_state", next_state)
        object.__setattr__(self, "fill", execution)
        digest = hashlib.sha256(json.dumps(self._payload(), sort_keys=True, separators=(",", ":"),
                                          allow_nan=False).encode()).hexdigest()
        if self.row_sha256 and _hash(self.row_sha256, "row_sha256") != digest:
            raise TrajectoryError("provided row_sha256 does not match transition content")
        object.__setattr__(self, "row_sha256", digest)

    def _payload(self) -> dict[str, Any]:
        def thaw(value: Any) -> Any:
            if isinstance(value, dict) or isinstance(value, MappingProxyType):
                return {key: thaw(item) for key, item in value.items()}
            if isinstance(value, tuple):
                return [thaw(item) for item in value]
            return value

        return {
            "episode": {name: getattr(self.episode, name) for name in self.episode.__dataclass_fields__},
            "decision_id": self.decision_id,
            "action_decision_ts": self.action_decision_ts.isoformat(),
            "state_available_at": self.state_available_at.isoformat(),
            "first_eligible_fill_ts": self.first_eligible_fill_ts.isoformat(),
            "state": thaw(self.state),
            "eligible_actions": self.eligible_actions,
            "chosen_action": self.chosen_action,
            "propensity_status": self.propensity_status.value,
            "action_probability": self.action_probability,
            "outcome_status": self.outcome_status,
            "fill": thaw(self.fill),
            "reward": self.reward,
            "next_state": thaw(self.next_state),
            "next_state_available_at": (self.next_state_available_at.isoformat()
                                         if self.next_state_available_at else None),
            "done": self.done,
            "evidence": self.evidence.value,
            "provenance_sha256": self.provenance_sha256,
            "source_event_sha256": self.source_event_sha256,
            "rejected_reason_codes": self.rejected_reason_codes,
            "reward_horizon": (None if self.reward_horizon is None else {
                "horizon_id": self.reward_horizon.horizon_id,
                "unit": self.reward_horizon.unit.value,
                "minimum_elapsed_units": self.reward_horizon.minimum_elapsed_units,
                "minimum_delay_seconds": self.reward_horizon.minimum_delay_seconds,
                "resolution_event": self.reward_horizon.resolution_event,
            }),
            "reward_elapsed_units": self.reward_elapsed_units,
            "reward_resolution_event": self.reward_resolution_event,
            "reward_matured_at": (self.reward_matured_at.isoformat()
                                   if self.reward_matured_at else None),
        }


@dataclass(frozen=True, slots=True)
class TrajectorySnapshot:
    """Canonical audit snapshot with invalid episodes excluded from its training partition."""

    payload: bytes
    sha256: str
    transition_count: int
    episode_count: int
    eligible_transition_count: int
    excluded_episode_count: int
    training_ready: bool
    blockers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ParquetTrajectorySnapshot:
    parquet_path: str
    manifest_path: str
    row_count: int
    parquet_sha256: str
    manifest_sha256: str
    schema_sha256: str


@dataclass(frozen=True, slots=True)
class TransitionRewardEligibility:
    """Point-in-time reward/data-rights gate bound to one immutable transition hash."""

    decision_id: str
    transition_sha256: str
    eligible: bool
    blockers: tuple[str, ...]
    quote_coverage_fraction: float
    quote_evidence_sha256: str
    report_payload: bytes
    report_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.decision_id, str) or not self.decision_id.strip():
            raise TrajectoryError("reward-eligibility decision identity is required")
        _hash(self.transition_sha256, "transition_sha256")
        _hash(self.quote_evidence_sha256, "quote_evidence_sha256")
        _hash(self.report_sha256, "report_sha256")
        if (not isinstance(self.report_payload, bytes)
                or hashlib.sha256(self.report_payload).hexdigest() != self.report_sha256):
            raise TrajectoryError("reward-eligibility report payload hash mismatch")
        if (isinstance(self.quote_coverage_fraction, bool)
                or not isinstance(self.quote_coverage_fraction, (int, float))
                or not math.isfinite(self.quote_coverage_fraction)
                or not 0 <= self.quote_coverage_fraction <= 1):
            raise TrajectoryError("reward-eligibility quote coverage must be a finite fraction")
        if (type(self.eligible) is not bool or not isinstance(self.blockers, tuple)
                or any(not isinstance(reason, str) or not reason for reason in self.blockers)
                or tuple(sorted(set(self.blockers))) != self.blockers
                or self.eligible != (not self.blockers)):
            raise TrajectoryError("reward-eligibility state and blocker list are inconsistent")
        try:
            report = json.loads(self.report_payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TrajectoryError("reward-eligibility report is not valid JSON") from exc
        if (not isinstance(report, dict)
                or report.get("decision_id") != self.decision_id
                or report.get("transition_sha256") != self.transition_sha256
                or report.get("eligible") is not self.eligible
                or tuple(report.get("blockers", ())) != self.blockers
                or report.get("observed_quote_coverage") != self.quote_coverage_fraction
                or report.get("quote_evidence_sha256") != self.quote_evidence_sha256):
            raise TrajectoryError("reward-eligibility report and typed summary are inconsistent")


def evaluate_transition_reward_eligibility(
    transition: Transition, *, unresolved_fill_count: int,
    quote_history: QuoteHistoryCoverage, minimum_quote_coverage: float,
    required_sources: tuple[str, ...],
    permissions: tuple[DataPermission, ...], observed_on: date,
    retention_checked_on: date,
) -> TransitionRewardEligibility:
    """Fail closed unless outcome, quote coverage and source-specific rights are evidenced.

    Permission evidence is purpose-scoped: RESEARCH must cover the session's observation
    date and RETENTION must cover the dataset's current retention-check date. The caller
    must pass the coverage report's content hash rather than a narrative or display label.
    """
    if not isinstance(transition, Transition):
        raise TrajectoryError("reward eligibility needs a validated transition")
    if type(unresolved_fill_count) is not int or unresolved_fill_count < 0:
        raise TrajectoryError("unresolved fill count must be a non-negative integer")
    if not isinstance(quote_history, QuoteHistoryCoverage):
        raise TrajectoryError("interval-scoped archived quote-history evidence is required")
    if (isinstance(minimum_quote_coverage, bool) or not isinstance(minimum_quote_coverage, (int, float))
            or not math.isfinite(minimum_quote_coverage) or not 0 < minimum_quote_coverage <= 1):
        raise TrajectoryError("minimum quote coverage must be a finite fraction in (0, 1]")
    observed_quote_coverage = quote_history.coverage_fraction
    quote_hash = _hash(quote_history.report_sha256, "quote_history.report_sha256")
    if not isinstance(required_sources, tuple) or not required_sources or any(
        not isinstance(source, str) or not source.strip() for source in required_sources
    ) or len(set(required_sources)) != len(required_sources):
        raise TrajectoryError("unique required data source IDs are required")
    if not isinstance(permissions, tuple) or any(not isinstance(row, DataPermission) for row in permissions):
        raise TrajectoryError("typed source permissions are required")
    if not isinstance(observed_on, date) or not isinstance(retention_checked_on, date):
        raise TrajectoryError("permission check dates are required")

    blockers: list[str] = []
    if transition.reward is None or transition.next_state is None:
        blockers.append("REWARD_OUTCOME_UNRESOLVED")
    if transition.outcome_status in {"PENDING", "UNKNOWN"}:
        blockers.append("EXECUTION_OUTCOME_UNRESOLVED")
    if transition.outcome_status in {"OBSERVED_FILL", "FILLED", "PARTIAL_FILL"} and transition.fill is None:
        blockers.append("FILL_EVIDENCE_MISSING")
    if unresolved_fill_count:
        blockers.append("UNRESOLVED_FILLS_PRESENT")
    if quote_history.instrument_id != transition.episode.instrument_id:
        blockers.append("QUOTE_HISTORY_INSTRUMENT_MISMATCH")
    if (quote_history.start > transition.action_decision_ts
            or quote_history.end < transition.first_eligible_fill_ts
            or quote_history.as_of < quote_history.end):
        blockers.append("QUOTE_HISTORY_WINDOW_INCOMPLETE")
    if observed_quote_coverage < minimum_quote_coverage:
        blockers.append("INSUFFICIENT_QUOTE_HISTORY")

    permission_evidence: list[dict[str, str]] = []
    sources_for_rights = set(required_sources) | set(quote_history.sources)
    for source_id in sorted(sources_for_rights):
        for use, checked_on in ((DataUse.RESEARCH, observed_on),
                                (DataUse.RETENTION, retention_checked_on)):
            effective = sorted(
                (permission for permission in permissions
                 if permission.allows(source_id=source_id, use=use, on=checked_on)),
                key=lambda permission: (permission.evidence_ref, permission.reviewer or ""),
            )
            if not effective:
                blockers.append(f"DATA_RIGHTS_MISSING:{source_id}:{use.value}")
            for permission in effective:
                permission_evidence.append({
                    "source_id": permission.source_id,
                    "use": permission.use.value,
                    "effective_from": permission.effective_from.isoformat()
                    if permission.effective_from else "",
                    "effective_through": permission.effective_through.isoformat()
                    if permission.effective_through else "",
                    "evidence_ref": permission.evidence_ref,
                    "reviewer": permission.reviewer or "",
                    "status": permission.status.value,
                })
    blockers = sorted(set(blockers))
    report = {
        "decision_id": transition.decision_id,
        "transition_sha256": transition.row_sha256,
        "unresolved_fill_count": unresolved_fill_count,
        "observed_quote_coverage": observed_quote_coverage,
        "minimum_quote_coverage": minimum_quote_coverage,
        "quote_evidence_sha256": quote_hash,
        "quote_history": {
            "venue": quote_history.venue, "instrument_id": quote_history.instrument_id,
            "start": quote_history.start.isoformat(), "end": quote_history.end.isoformat(),
            "as_of": quote_history.as_of.isoformat(),
            "observed_valid_quotes": quote_history.observed_valid_quotes,
            "expected_quotes": quote_history.expected_quotes,
            "sources": quote_history.sources,
            "events_sha256": quote_history.events_sha256,
            "report_sha256": quote_history.report_sha256,
        },
        "required_sources": sorted(required_sources),
        "permission_check_dates": {"observed_on": observed_on.isoformat(),
                                   "retention_checked_on": retention_checked_on.isoformat()},
        "permissions": permission_evidence,
        "eligible": not blockers,
        "blockers": blockers,
    }
    report_payload = json.dumps(report, sort_keys=True, separators=(",", ":"),
                                ensure_ascii=True).encode("utf-8")
    report_sha = hashlib.sha256(report_payload).hexdigest()
    return TransitionRewardEligibility(transition.decision_id, transition.row_sha256,
                                      not blockers, tuple(blockers), observed_quote_coverage,
                                      quote_hash, report_payload, report_sha)


def _episode_sort_key(episode: EpisodeKey) -> tuple[str, ...]:
    return (episode.dataset_version, episode.instrument_id, episode.session_id,
            episode.strategy_id, episode.behavior_policy_version, episode.account_id,
            episode.episode_id)


def build_trajectory_snapshot(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...] = (),
    require_reward_horizon: bool = False,
) -> TrajectorySnapshot:
    """Build deterministic, chronological JSON bytes from immutable transitions.

    Caller order and host filesystem do not affect the snapshot. A single episode cannot
    contain duplicate decisions, non-increasing decision clocks, rows after a terminal row,
    or a broken state-to-next-state link. Unresolved outcomes are preserved for audit but
    prevent their entire episode from entering the training partition, while valid episodes
    remain usable and every excluded row stays in the audit section.
    """
    if not isinstance(transitions, tuple) or not transitions:
        raise TrajectoryError("trajectory snapshot needs a non-empty transition tuple")
    if any(not isinstance(row, Transition) for row in transitions):
        raise TrajectoryError("trajectory snapshot accepts only validated Transition rows")
    if type(require_reward_horizon) is not bool:
        raise TrajectoryError("require_reward_horizon must be boolean")

    ordered = sorted(transitions, key=lambda row: (
        _episode_sort_key(row.episode), row.action_decision_ts, row.decision_id,
    ))
    dataset_decisions = [row.decision_id for row in ordered]
    if len(dataset_decisions) != len(set(dataset_decisions)):
        raise TrajectoryError("decision IDs must be unique within a dataset snapshot")
    groups: dict[EpisodeKey, list[Transition]] = {}
    for row in ordered:
        groups.setdefault(row.episode, []).append(row)

    if not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    ):
        raise TrajectoryError("typed reward-eligibility evidence is required")
    evidence_by_decision: dict[str, TransitionRewardEligibility] = {}
    for evidence in reward_eligibility:
        if evidence.decision_id in evidence_by_decision:
            raise TrajectoryError("reward-eligibility evidence must be unique per decision")
        evidence_by_decision[evidence.decision_id] = evidence

    blockers: list[str] = []
    rows: list[dict[str, Any]] = []
    training_episodes: list[dict[str, Any]] = []
    excluded_episodes: list[dict[str, Any]] = []
    used_evidence: set[str] = set()
    for episode_key in sorted(groups, key=_episode_sort_key):
        episode_rows = groups[episode_key]
        seen_decisions: set[str] = set()
        previous: Transition | None = None
        episode_blockers: list[str] = []
        episode_payloads: list[dict[str, Any]] = []
        for row in episode_rows:
            if row.decision_id in seen_decisions:
                raise TrajectoryError("decision IDs must be unique within an episode")
            seen_decisions.add(row.decision_id)
            if previous is not None:
                if row.action_decision_ts <= previous.action_decision_ts:
                    raise TrajectoryError("episode decision clocks must be strictly increasing")
                if previous.done:
                    raise TrajectoryError("terminal transition cannot be followed by another row")
                if previous.next_state is None or dict(previous.next_state) != dict(row.state):
                    raise TrajectoryError("adjacent transitions must link previous next_state to current state")
                if previous.next_state_available_at != row.state_available_at:
                    raise TrajectoryError("adjacent state availability clocks must link exactly")
            if row.reward is None or row.next_state is None:
                episode_blockers.append(f"UNRESOLVED_REWARD:{row.episode.episode_id}:{row.decision_id}")
            elif require_reward_horizon and row.reward_horizon is None:
                episode_blockers.append(f"REWARD_HORIZON_MISSING:{row.decision_id}")
            eligibility = evidence_by_decision.get(row.decision_id)
            if eligibility is None:
                episode_blockers.append(f"REWARD_ELIGIBILITY_UNVERIFIED:{row.decision_id}")
            elif eligibility.transition_sha256 != row.row_sha256:
                raise TrajectoryError("reward-eligibility evidence belongs to another transition row")
            else:
                if hashlib.sha256(eligibility.report_payload).hexdigest() != eligibility.report_sha256:
                    raise TrajectoryError("reward-eligibility report hash mismatch")
                try:
                    report = json.loads(eligibility.report_payload)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise TrajectoryError("reward-eligibility report is not valid JSON") from exc
                if (not isinstance(report, dict)
                        or report.get("decision_id") != row.decision_id
                        or report.get("transition_sha256") != row.row_sha256
                        or report.get("eligible") is not eligibility.eligible
                        or tuple(report.get("blockers", ())) != eligibility.blockers
                        or report.get("observed_quote_coverage") != eligibility.quote_coverage_fraction
                        or report.get("quote_evidence_sha256") != eligibility.quote_evidence_sha256):
                    raise TrajectoryError("reward-eligibility report does not match its typed summary")
                used_evidence.add(row.decision_id)
                if not eligibility.eligible:
                    episode_blockers.extend(f"{row.decision_id}:{reason}"
                                             for reason in eligibility.blockers)
            payload = row._payload()
            payload["row_sha256"] = row.row_sha256
            rows.append(payload)
            episode_payloads.append(payload)
            previous = row
        if episode_blockers:
            blockers.extend(episode_blockers)
            excluded_episodes.append({
                "episode": {name: getattr(episode_key, name)
                            for name in episode_key.__dataclass_fields__},
                "decision_ids": [row.decision_id for row in episode_rows],
                "blockers": sorted(set(episode_blockers)),
            })
        else:
            training_episodes.append({
                "episode": {name: getattr(episode_key, name)
                            for name in episode_key.__dataclass_fields__},
                "transitions": episode_payloads,
            })

    unused_evidence = set(evidence_by_decision) - used_evidence
    if unused_evidence:
        raise TrajectoryError("reward-eligibility evidence contains rows outside the snapshot")

    document = {
        "schema": "fb.learning.trajectory_snapshot.v1",
        "transition_count": len(rows),
        "episode_count": len(groups),
        "transitions": rows,
        "training_ready": bool(training_episodes),
        "training_transition_count": sum(len(item["transitions"]) for item in training_episodes),
        "training_episodes": training_episodes,
        "excluded_episodes": excluded_episodes,
        "reward_eligibility": [
            {"decision_id": row.decision_id, "transition_sha256": row.transition_sha256,
             "eligible": row.eligible, "blockers": row.blockers,
             "quote_coverage_fraction": row.quote_coverage_fraction,
             "quote_evidence_sha256": row.quote_evidence_sha256,
             "report_sha256": row.report_sha256,
             "report": json.loads(row.report_payload)}
            for row in sorted(reward_eligibility, key=lambda item: item.decision_id)
        ],
    }
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("utf-8")
    eligible_count = sum(len(item["transitions"]) for item in training_episodes)
    return TrajectorySnapshot(encoded, hashlib.sha256(encoded).hexdigest(), len(rows),
                              len(groups), eligible_count, len(excluded_episodes),
                              bool(training_episodes), tuple(sorted(set(blockers))))


def write_trajectory_snapshot(snapshot: TrajectorySnapshot, path: str | Path) -> str:
    """Atomically persist canonical snapshot bytes and return their verified SHA-256."""
    if not isinstance(snapshot, TrajectorySnapshot):
        raise TrajectoryError("a validated trajectory snapshot is required")
    if hashlib.sha256(snapshot.payload).hexdigest() != snapshot.sha256:
        raise TrajectoryError("snapshot payload hash mismatch")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.",
                                         suffix=".tmp", delete=False) as handle:
            temporary_path = handle.name
            handle.write(snapshot.payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    if hashlib.sha256(destination.read_bytes()).hexdigest() != snapshot.sha256:
        raise TrajectoryError("persisted snapshot hash differs from canonical content")
    return snapshot.sha256


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".tmp", delete=False) as handle:
            temporary_path = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def write_trajectory_parquet_snapshot(snapshot: TrajectorySnapshot,
                                      path: str | Path) -> ParquetTrajectorySnapshot:
    """Write the eligible training partition to Parquet with a content/schema manifest.

    The writer reads only the already-built local snapshot and makes no network calls.
    Excluded audit episodes stay in the JSON source snapshot referenced by its hash.
    """
    if not isinstance(snapshot, TrajectorySnapshot):
        raise TrajectoryError("a validated trajectory snapshot is required")
    if hashlib.sha256(snapshot.payload).hexdigest() != snapshot.sha256:
        raise TrajectoryError("snapshot payload hash mismatch")
    if not snapshot.training_ready or snapshot.eligible_transition_count < 1:
        raise TrajectoryError("Parquet export requires at least one eligible training transition")
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise TrajectoryError("pyarrow is required for Parquet trajectory export") from exc

    try:
        document = json.loads(snapshot.payload)
        episodes = document["training_episodes"]
        records = []
        for episode in episodes:
            identity = episode["episode"]
            for row in episode["transitions"]:
                records.append({
                    "dataset_version": identity["dataset_version"],
                    "instrument_id": identity["instrument_id"],
                    "session_id": identity["session_id"],
                    "strategy_id": identity["strategy_id"],
                    "behavior_policy_version": identity["behavior_policy_version"],
                    "account_id": identity["account_id"],
                    "episode_id": identity["episode_id"],
                    "decision_id": row["decision_id"],
                    "action_decision_ts": row["action_decision_ts"],
                    "state_available_at": row["state_available_at"],
                    "first_eligible_fill_ts": row["first_eligible_fill_ts"],
                    "state_json": json.dumps(row["state"], sort_keys=True, separators=(",", ":")),
                    "eligible_actions_json": json.dumps(row["eligible_actions"], separators=(",", ":")),
                    "chosen_action": row["chosen_action"],
                    "propensity_status": row["propensity_status"],
                    "action_probability": row["action_probability"],
                    "outcome_status": row["outcome_status"],
                    "fill_json": (None if row["fill"] is None else
                                  json.dumps(row["fill"], sort_keys=True, separators=(",", ":"))),
                    "reward": row["reward"],
                    "next_state_json": (None if row["next_state"] is None else
                                         json.dumps(row["next_state"], sort_keys=True,
                                                    separators=(",", ":"))),
                    "next_state_available_at": row["next_state_available_at"],
                    "done": row["done"],
                    "evidence": row["evidence"],
                    "provenance_sha256": row["provenance_sha256"],
                    "source_event_sha256": row["source_event_sha256"],
                    "rejected_reason_codes_json": json.dumps(row["rejected_reason_codes"],
                                                               separators=(",", ":")),
                    "row_sha256": row["row_sha256"],
                })
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise TrajectoryError("trajectory snapshot payload is malformed") from exc
    if len(records) != snapshot.eligible_transition_count:
        raise TrajectoryError("eligible transition count does not match snapshot payload")

    schema = pa.schema([
        pa.field(name, pa.string(), nullable=False) for name in (
            "dataset_version", "instrument_id", "session_id", "strategy_id",
            "behavior_policy_version", "account_id", "episode_id", "decision_id",
            "action_decision_ts", "state_available_at", "first_eligible_fill_ts",
            "state_json", "eligible_actions_json", "chosen_action", "propensity_status",
            "outcome_status",
        )
    ] + [
        pa.field("action_probability", pa.float64(), nullable=True),
        pa.field("fill_json", pa.string(), nullable=True),
        pa.field("reward", pa.float64(), nullable=True),
        pa.field("next_state_json", pa.string(), nullable=True),
        pa.field("next_state_available_at", pa.string(), nullable=True),
        pa.field("done", pa.bool_(), nullable=False),
        pa.field("evidence", pa.string(), nullable=False),
        pa.field("provenance_sha256", pa.string(), nullable=False),
        pa.field("source_event_sha256", pa.string(), nullable=False),
        pa.field("rejected_reason_codes_json", pa.string(), nullable=False),
        pa.field("row_sha256", pa.string(), nullable=False),
    ])
    try:
        table = pa.Table.from_pylist(records, schema=schema)
        sink = pa.BufferOutputStream()
        pq.write_table(table, sink, compression="zstd", use_dictionary=False,
                       write_statistics=True, data_page_version="1.0")
        parquet_bytes = sink.getvalue().to_pybytes()
    except (pa.ArrowException, TypeError, ValueError) as exc:
        raise TrajectoryError("Parquet trajectory serialization failed") from exc

    destination = Path(path)
    manifest_path = destination.with_suffix(destination.suffix + ".manifest.json")
    parquet_hash = hashlib.sha256(parquet_bytes).hexdigest()
    schema_rows = [{"name": field.name, "type": str(field.type), "nullable": field.nullable}
                   for field in schema]
    schema_bytes = json.dumps(schema_rows, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True).encode("utf-8")
    schema_hash = hashlib.sha256(schema_bytes).hexdigest()
    training_decision_ids = {row["decision_id"] for row in records}
    eligibility_by_decision = {
        row["decision_id"]: row for row in document["reward_eligibility"]
        if row["decision_id"] in training_decision_ids
    }
    if set(eligibility_by_decision) != training_decision_ids:
        raise TrajectoryError("training partition lacks complete reward-eligibility evidence")
    manifest_body = {
        "schema": "fb.learning.trajectory_parquet_manifest.v1",
        "parquet_file": destination.name,
        "parquet_sha256": parquet_hash,
        "source_snapshot_sha256": snapshot.sha256,
        "schema_sha256": schema_hash,
        "columns": schema_rows,
        "row_count": len(records),
        "excluded_episode_count": snapshot.excluded_episode_count,
        "reward_eligibility": [eligibility_by_decision[key]
                                for key in sorted(eligibility_by_decision)],
        "network_independent": True,
    }
    manifest_hash = hashlib.sha256(json.dumps(
        manifest_body, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()
    manifest = dict(manifest_body, manifest_sha256=manifest_hash)
    manifest_bytes = (json.dumps(manifest, ensure_ascii=True, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(destination, parquet_bytes)
    _atomic_write_bytes(manifest_path, manifest_bytes)
    return ParquetTrajectorySnapshot(str(destination), str(manifest_path), len(records),
                                     parquet_hash, manifest_hash, schema_hash)


def verify_trajectory_parquet_snapshot(parquet_path: str | Path,
                                       manifest_path: str | Path | None = None) -> ParquetTrajectorySnapshot:
    """Verify Parquet bytes, schema, manifest, and row counts without network access."""
    parquet = Path(parquet_path)
    manifest_file = (Path(manifest_path) if manifest_path is not None else
                     parquet.with_suffix(parquet.suffix + ".manifest.json"))
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        parquet_hash = hashlib.sha256(parquet.read_bytes()).hexdigest()
    except (ImportError, OSError, json.JSONDecodeError) as exc:
        raise TrajectoryError("Parquet snapshot or manifest cannot be read") from exc
    if not isinstance(manifest, dict):
        raise TrajectoryError("Parquet manifest must be a JSON object")
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    manifest_hash = hashlib.sha256(canonical).hexdigest()
    if manifest.get("schema") != "fb.learning.trajectory_parquet_manifest.v1":
        raise TrajectoryError("unknown Parquet trajectory manifest schema")
    if manifest.get("parquet_sha256") != parquet_hash:
        raise TrajectoryError("Parquet bytes do not match the manifest")
    if manifest.get("manifest_sha256") != manifest_hash:
        raise TrajectoryError("Parquet manifest hash mismatch")
    if manifest.get("parquet_file") != parquet.name:
        raise TrajectoryError("Parquet file name does not match the manifest")
    _hash(str(manifest.get("source_snapshot_sha256", "")), "source_snapshot_sha256")
    try:
        table = pq.read_table(parquet)
    except (pa.ArrowException, OSError) as exc:
        raise TrajectoryError("Parquet snapshot payload cannot be decoded") from exc
    fields = [{"name": field.name, "type": str(field.type), "nullable": field.nullable}
              for field in table.schema]
    schema_hash = hashlib.sha256(json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()
    if fields != manifest.get("columns") or schema_hash != manifest.get("schema_sha256"):
        raise TrajectoryError("Parquet schema does not match the manifest")
    if table.num_rows != manifest.get("row_count") or manifest.get("network_independent") is not True:
        raise TrajectoryError("Parquet row count or offline replay contract is invalid")
    eligibility_rows = manifest.get("reward_eligibility")
    table_rows = {row["decision_id"]: row["row_sha256"]
                  for row in table.select(["decision_id", "row_sha256"]).to_pylist()}
    if not isinstance(eligibility_rows, list) or len(eligibility_rows) != len(table_rows):
        raise TrajectoryError("Parquet manifest is missing per-transition eligibility evidence")
    for evidence in eligibility_rows:
        if not isinstance(evidence, dict):
            raise TrajectoryError("Parquet manifest eligibility evidence is malformed")
        report = evidence.get("report")
        if not isinstance(report, dict):
            raise TrajectoryError("Parquet manifest eligibility report is missing")
        report_hash = hashlib.sha256(json.dumps(
            report, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("utf-8")).hexdigest()
        decision_id = evidence.get("decision_id")
        transition_hash = evidence.get("transition_sha256")
        if (decision_id not in table_rows or table_rows[decision_id] != transition_hash
                or evidence.get("eligible") is not True
                or report_hash != evidence.get("report_sha256")
                or report.get("decision_id") != decision_id
                or report.get("transition_sha256") != transition_hash
                or report.get("eligible") is not True):
            raise TrajectoryError("Parquet eligibility evidence does not match training rows")
    return ParquetTrajectorySnapshot(str(parquet), str(manifest_file), table.num_rows,
                                     parquet_hash, manifest_hash, schema_hash)


def read_trajectory_parquet_snapshot(parquet_path: str | Path,
                                     manifest_path: str | Path | None = None
                                     ) -> tuple[dict[str, Any], ...]:
    """Load verified recorded training rows locally, without network or broker access."""
    verify_trajectory_parquet_snapshot(parquet_path, manifest_path)
    try:
        import pyarrow.parquet as pq
        rows = pq.read_table(parquet_path).to_pylist()
    except (ImportError, OSError) as exc:
        raise TrajectoryError("verified Parquet rows cannot be read") from exc
    return tuple(rows)


__all__ = ["EpisodeKey", "PropensityStatus", "RewardHorizonSpec", "RewardHorizonUnit",
           "TrajectoryError", "TransitionRewardEligibility",
           "ParquetTrajectorySnapshot", "TrajectorySnapshot", "Transition", "TransitionEvidence",
           "build_trajectory_snapshot", "evaluate_transition_reward_eligibility",
           "read_trajectory_parquet_snapshot", "verify_trajectory_parquet_snapshot",
           "write_trajectory_parquet_snapshot",
           "write_trajectory_snapshot"]
