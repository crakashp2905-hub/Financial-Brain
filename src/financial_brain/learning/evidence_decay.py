"""Predeclared calibration and as-of application of rolling evidence decay."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Mapping

from .trajectory import TransitionEvidence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class EvidenceDecayError(ValueError):
    """Invalid decay preregistration, calibration sample, or as-of weight request."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EvidenceDecayError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise EvidenceDecayError(f"{name} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class EvidenceDecayPlan:
    plan_id: str
    preregistration_sha256: str
    predeclared_at: datetime
    arm_id: str
    base_policy_sha256: str
    candidate_half_lives_sessions: tuple[float, ...]
    warmup_observations: int
    selection_observations: int
    validation_observations: int
    block_length_sessions: int
    bootstrap_replicates: int
    trial_number: int
    trial_budget: int
    confidence_level: float = 0.95
    maximum_abs_return_bps: float = 100_000.0
    seed: str = "evidence-decay-calibration-v1"

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.plan_id, self.arm_id, self.seed)):
            raise EvidenceDecayError("plan, arm, and seed identities are required")
        _sha(self.preregistration_sha256, "preregistration_sha256")
        _sha(self.base_policy_sha256, "base_policy_sha256")
        _aware(self.predeclared_at, "predeclared_at")
        if (not isinstance(self.candidate_half_lives_sessions, tuple)
                or len(self.candidate_half_lives_sessions) < 2
                or any(not math.isfinite(value) or value <= 0
                       for value in self.candidate_half_lives_sessions)
                or len(set(self.candidate_half_lives_sessions)) != len(self.candidate_half_lives_sessions)):
            raise EvidenceDecayError("at least two unique positive candidate half-lives must be frozen")
        for name in ("warmup_observations", "selection_observations", "validation_observations",
                     "block_length_sessions", "trial_number", "trial_budget"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise EvidenceDecayError(f"{name} must be a positive integer")
        if self.validation_observations < 2:
            raise EvidenceDecayError("at least two independent validation sessions are required")
        if (self.block_length_sessions > self.validation_observations
                or not 1 <= self.trial_number <= self.trial_budget):
            raise EvidenceDecayError("block length or predeclared trial number/budget is invalid")
        if type(self.bootstrap_replicates) is not int or not 100 <= self.bootstrap_replicates <= 1_000_000:
            raise EvidenceDecayError("bootstrap replicates must be between 100 and one million")
        if (not math.isfinite(self.confidence_level) or not 0.5 < self.confidence_level < 1
                or not math.isfinite(self.maximum_abs_return_bps)
                or self.maximum_abs_return_bps <= 0):
            raise EvidenceDecayError("confidence and return bound must be finite and valid")


@dataclass(frozen=True, slots=True)
class EvidenceDecayObservation:
    sequence: int
    session_id: str
    arm_id: str
    decided_at: datetime
    matured_at: datetime
    realized_net_return_bps: float
    source_event_sha256: str
    evidence: TransitionEvidence
    quote_backed: bool

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise EvidenceDecayError("session sequence must be a positive integer")
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.session_id, self.arm_id)):
            raise EvidenceDecayError("session and arm IDs are required")
        decided = _aware(self.decided_at, "decided_at")
        matured = _aware(self.matured_at, "matured_at")
        if matured <= decided:
            raise EvidenceDecayError("return label must mature after its frozen decision")
        if (isinstance(self.realized_net_return_bps, bool)
                or not isinstance(self.realized_net_return_bps, (float, int))
                or not math.isfinite(self.realized_net_return_bps)):
            raise EvidenceDecayError("matured after-cost return must be finite")
        _sha(self.source_event_sha256, "source_event_sha256")
        if self.evidence not in {
            TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD,
        } or self.quote_backed is not True:
            raise EvidenceDecayError("decay calibration needs prospective, quote-backed outcomes")
        object.__setattr__(self, "decided_at", decided)
        object.__setattr__(self, "matured_at", matured)


@dataclass(frozen=True, slots=True)
class EvidenceDecayCalibration:
    plan_sha256: str
    arm_id: str
    enabled: bool
    selected_half_life_sessions: float | None
    selection_mse_by_half_life: Mapping[float, float]
    validation_session_count: int
    validation_mean_mse_delta: float | None
    adjusted_interval_lower: float | None
    adjusted_interval_upper: float | None
    trial_number: int
    trial_budget: int
    conclusion: str
    observation_window_sha256: str
    calibration_sha256: str


@dataclass(frozen=True, slots=True)
class EvidenceDecayWeights:
    as_of_sequence: int
    weights_by_session_id: Mapping[str, float]
    half_life_sessions: float | None
    enabled: bool
    calibration_sha256: str
    receipt_sha256: str


def _forecast(history: tuple[EvidenceDecayObservation, ...], as_of: EvidenceDecayObservation,
              half_life: float | None) -> float:
    if not history:
        return 0.0
    weights = [1.0 if half_life is None else
               math.exp(-math.log(2.0) * (as_of.sequence - row.sequence) / half_life)
               for row in history]
    total = sum(weights)
    return sum(weight * row.realized_net_return_bps
               for weight, row in zip(weights, history, strict=True)) / total


def calibrate_evidence_decay(
    observations: tuple[EvidenceDecayObservation, ...], *, plan: EvidenceDecayPlan,
) -> EvidenceDecayCalibration:
    """Select a frozen half-life on a selection window and verify it on later holdout.

    A moving session-block bootstrap and trial-budget-adjusted interval gate activation.
    If the selected decay does not beat the no-decay forecast out of sample with the
    full adjusted interval below zero MSE difference, decay remains disabled.
    """
    if not isinstance(plan, EvidenceDecayPlan):
        raise EvidenceDecayError("typed predeclared decay plan is required")
    if not isinstance(observations, tuple) or any(
        not isinstance(row, EvidenceDecayObservation) for row in observations
    ):
        raise EvidenceDecayError("typed calibration outcomes are required")
    total_needed = (plan.warmup_observations + plan.selection_observations
                    + plan.validation_observations)
    if len(observations) < total_needed:
        raise EvidenceDecayError("calibration data does not cover frozen warmup, selection, and validation windows")
    if any(row.arm_id != plan.arm_id for row in observations):
        raise EvidenceDecayError("calibration rows must belong to the frozen arm")
    if tuple(row.sequence for row in observations) != tuple(
        range(observations[0].sequence, observations[0].sequence + len(observations))
    ):
        raise EvidenceDecayError("observation sequence must be complete and chronologically ordered")
    if any(later.decided_at <= earlier.decided_at
           for earlier, later in zip(observations, observations[1:])):
        raise EvidenceDecayError("decay observations must have strictly ordered decision times")
    if len({row.session_id for row in observations}) != len(observations):
        raise EvidenceDecayError("session IDs must be unique")
    if observations[0].decided_at < _aware(plan.predeclared_at, "predeclared_at"):
        raise EvidenceDecayError("decay candidates and windows must be preregistered before observations")
    if any(abs(row.realized_net_return_bps) > plan.maximum_abs_return_bps
           for row in observations[:total_needed]):
        raise EvidenceDecayError("calibration return exceeds the frozen bound")

    begin = plan.warmup_observations
    selection_end = begin + plan.selection_observations
    validation_end = selection_end + plan.validation_observations
    selection_errors: dict[float, float] = {}
    for half_life in plan.candidate_half_lives_sessions:
        errors = []
        for index in range(begin, selection_end):
            current = observations[index]
            available_history = tuple(row for row in observations[:index]
                                      if row.matured_at <= current.decided_at)
            if len(available_history) < plan.warmup_observations:
                raise EvidenceDecayError("warmup outcomes were not mature by selection decisions")
            prediction = _forecast(available_history, current, half_life)
            errors.append((prediction - current.realized_net_return_bps) ** 2)
        selection_errors[half_life] = sum(errors) / len(errors)
    baseline_selection_error = []
    for index in range(begin, selection_end):
        current = observations[index]
        available_history = tuple(row for row in observations[:index]
                                  if row.matured_at <= current.decided_at)
        baseline_selection_error.append(
            (_forecast(available_history, current, None) - current.realized_net_return_bps) ** 2
        )
    baseline_mse = sum(baseline_selection_error) / len(baseline_selection_error)
    selected_half_life = min(plan.candidate_half_lives_sessions,
                             key=lambda value: (selection_errors[value], value))
    selection_delta = selection_errors[selected_half_life] - baseline_mse
    if selection_delta >= 0:
        return _disabled_calibration(plan, observations[:validation_end], selection_errors,
                                      "NO_SELECTION_WINDOW_IMPROVEMENT")

    validation_deltas: list[float] = []
    for index in range(selection_end, validation_end):
        current = observations[index]
        available_history = tuple(row for row in observations[:index]
                                  if row.matured_at <= current.decided_at)
        if len(available_history) < plan.warmup_observations:
            raise EvidenceDecayError("validation decision uses outcomes that were not yet mature")
        decayed_error = (_forecast(available_history, current, selected_half_life)
                         - current.realized_net_return_bps) ** 2
        baseline_error = (_forecast(available_history, current, None)
                          - current.realized_net_return_bps) ** 2
        validation_deltas.append(decayed_error - baseline_error)
    lower, upper = _block_interval(validation_deltas, plan)
    mean_delta = sum(validation_deltas) / len(validation_deltas)
    enabled = upper < 0
    return _build_calibration(
        plan, observations[:validation_end], selection_errors, selected_half_life,
        validation_deltas, lower, upper, enabled,
        "DECAY_ENABLED_AFTER_HOLDOUT" if enabled else "HOLDOUT_NOT_SIGNIFICANT",
        mean_delta,
    )


def apply_evidence_decay_weights(
    observations: tuple[EvidenceDecayObservation, ...], *,
    calibration: EvidenceDecayCalibration, plan: EvidenceDecayPlan,
    as_of_sequence: int,
) -> EvidenceDecayWeights:
    """Apply only a plan-matched, calibrated half-life to information available as of time."""
    if calibration.plan_sha256 != _plan_hash(plan) or calibration.arm_id != plan.arm_id:
        raise EvidenceDecayError("calibration receipt does not match the frozen decay plan")
    if not isinstance(observations, tuple) or any(
        not isinstance(row, EvidenceDecayObservation) for row in observations
    ):
        raise EvidenceDecayError("typed evidence observations are required")
    if type(as_of_sequence) is not int or as_of_sequence < 1:
        raise EvidenceDecayError("as-of session sequence must be positive")
    ordered = tuple(sorted(observations, key=lambda row: row.sequence))
    if len({row.sequence for row in ordered}) != len(ordered):
        raise EvidenceDecayError("evidence session sequences must be unique")
    if ordered and tuple(row.sequence for row in ordered) != tuple(
        range(ordered[0].sequence, ordered[0].sequence + len(ordered))
    ):
        raise EvidenceDecayError("as-of evidence history cannot silently omit sessions")
    required = (plan.warmup_observations + plan.selection_observations
                + plan.validation_observations)
    if len(ordered) < required or as_of_sequence <= ordered[required - 1].sequence:
        raise EvidenceDecayError("decay can be applied only after its untouched calibration holdout")
    verified = calibrate_evidence_decay(ordered[:required], plan=plan)
    if verified != calibration or verified.calibration_sha256 != calibration.calibration_sha256:
        raise EvidenceDecayError("calibration receipt does not match recomputed frozen-window evidence")
    as_of_rows = tuple(row for row in ordered if row.sequence == as_of_sequence)
    if len(as_of_rows) != 1 or as_of_rows[0].arm_id != plan.arm_id:
        raise EvidenceDecayError("as-of session must exist once in the frozen arm history")
    as_of_time = as_of_rows[0].decided_at
    eligible = tuple(row for row in ordered
                     if row.arm_id == plan.arm_id and row.sequence <= as_of_sequence
                     and row.matured_at <= as_of_time)
    future = tuple(row for row in ordered if row.sequence > as_of_sequence)
    if not eligible or any(row.sequence > as_of_sequence for row in eligible):
        raise EvidenceDecayError("no eligible as-of evidence rows are available")
    if not calibration.enabled:
        weights = {row.session_id: 1.0 for row in eligible}
        half_life = None
    else:
        half_life = calibration.selected_half_life_sessions
        if half_life is None:
            raise EvidenceDecayError("enabled calibration is missing its selected half-life")
        latest = max(row.sequence for row in eligible)
        weights = {row.session_id: math.exp(-math.log(2.0) * (latest - row.sequence) / half_life)
                   for row in eligible}
    body = {
        "as_of_sequence": as_of_sequence, "weights": weights,
        "half_life_sessions": half_life, "enabled": calibration.enabled,
        "calibration_sha256": calibration.calibration_sha256,
        "future_rows_excluded": len(future),
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return EvidenceDecayWeights(
        as_of_sequence, MappingProxyType(weights), half_life, calibration.enabled,
        calibration.calibration_sha256, digest,
    )


def _plan_hash(plan: EvidenceDecayPlan) -> str:
    body = {name: (getattr(plan, name).isoformat()
                   if isinstance(getattr(plan, name), datetime)
                   else getattr(plan, name)) for name in plan.__dataclass_fields__}
    return hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


def _block_interval(values: list[float], plan: EvidenceDecayPlan) -> tuple[float, float]:
    seed_material = json.dumps({"plan": _plan_hash(plan), "values": values},
                               sort_keys=True, separators=(",", ":"), allow_nan=False)
    seed = int.from_bytes(hashlib.sha256(seed_material.encode()).digest()[:8], "big")
    rng = random.Random(seed)
    count = len(values)
    means = []
    for _ in range(plan.bootstrap_replicates):
        sample: list[float] = []
        while len(sample) < count:
            start = rng.randrange(count)
            sample.extend(values[(start + offset) % count]
                          for offset in range(plan.block_length_sessions))
        means.append(sum(sample[:count]) / count)
    means.sort()
    alpha = (1.0 - plan.confidence_level) / plan.trial_budget
    low_location = (len(means) - 1) * alpha / 2.0
    high_location = (len(means) - 1) * (1.0 - alpha / 2.0)
    return means[math.floor(low_location)], means[math.ceil(high_location)]


def _disabled_calibration(
    plan: EvidenceDecayPlan, observations: tuple[EvidenceDecayObservation, ...],
    errors: dict[float, float], reason: str,
) -> EvidenceDecayCalibration:
    return _build_calibration(plan, observations, errors, None, [], None, None, False, reason, None)


def _build_calibration(
    plan: EvidenceDecayPlan, observations: tuple[EvidenceDecayObservation, ...],
    errors: dict[float, float], selected: float | None, deltas: list[float],
    lower: float | None, upper: float | None, enabled: bool, conclusion: str,
    mean_delta: float | None,
) -> EvidenceDecayCalibration:
    window_material = [(row.session_id, row.source_event_sha256,
                        row.realized_net_return_bps) for row in observations]
    window_hash = hashlib.sha256(json.dumps(
        window_material, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    plan_hash = _plan_hash(plan)
    body = {
        "plan_sha256": plan_hash, "arm_id": plan.arm_id, "enabled": enabled,
        "selected_half_life_sessions": selected,
        "selection_mse_by_half_life": {str(key): value for key, value in sorted(errors.items())},
        "validation_session_count": len(deltas), "validation_mean_mse_delta": mean_delta,
        "adjusted_interval_lower": lower, "adjusted_interval_upper": upper,
        "trial_number": plan.trial_number, "trial_budget": plan.trial_budget,
        "conclusion": conclusion, "observation_window_sha256": window_hash,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return EvidenceDecayCalibration(
        plan_hash, plan.arm_id, enabled, selected, MappingProxyType(dict(errors)),
        len(deltas), mean_delta, lower, upper, plan.trial_number, plan.trial_budget,
        conclusion, window_hash, digest,
    )


__all__ = [
    "EvidenceDecayCalibration", "EvidenceDecayError", "EvidenceDecayObservation",
    "EvidenceDecayPlan", "EvidenceDecayWeights", "apply_evidence_decay_weights",
    "calibrate_evidence_decay",
]
