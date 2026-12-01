"""Predeclared, paired session-block comparison of regime and global policies."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .trajectory import TransitionEvidence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class RegimeComparisonError(ValueError):
    """Invalid preregistration, evidence, dependence block, or paired session data."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise RegimeComparisonError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise RegimeComparisonError(f"{name} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class RegimePolicySession:
    session_ordinal: int
    session_id: str
    regime_id: str
    decided_at: datetime
    reward_matured_at: datetime
    regime_gross_bps: float
    regime_cost_bps: float
    global_gross_bps: float
    global_cost_bps: float
    regime_decision_sha256: str
    global_decision_sha256: str
    source_event_sha256: str
    evidence: TransitionEvidence
    quote_backed: bool

    def __post_init__(self) -> None:
        if type(self.session_ordinal) is not int or self.session_ordinal < 1:
            raise RegimeComparisonError("session ordinal must be a positive integer")
        if any(not isinstance(value, str) or not value.strip()
               for value in (self.session_id, self.regime_id)):
            raise RegimeComparisonError("session and regime IDs are required")
        decided = _aware(self.decided_at, "decided_at")
        matured = _aware(self.reward_matured_at, "reward_matured_at")
        if matured <= decided:
            raise RegimeComparisonError("paired rewards must mature after both frozen decisions")
        for name in ("regime_gross_bps", "regime_cost_bps", "global_gross_bps", "global_cost_bps"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise RegimeComparisonError(f"{name} must be finite")
        if self.regime_cost_bps < 0 or self.global_cost_bps < 0:
            raise RegimeComparisonError("transaction costs cannot be negative")
        _sha(self.regime_decision_sha256, "regime_decision_sha256")
        _sha(self.global_decision_sha256, "global_decision_sha256")
        _sha(self.source_event_sha256, "source_event_sha256")
        if not isinstance(self.evidence, TransitionEvidence) or self.evidence not in {
            TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
            TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD,
        }:
            raise RegimeComparisonError("comparison requires prospective or independently attested evidence")
        if type(self.quote_backed) is not bool or not self.quote_backed:
            raise RegimeComparisonError("paired policy outcomes must be quote-backed")
        object.__setattr__(self, "decided_at", decided)
        object.__setattr__(self, "reward_matured_at", matured)

    @property
    def regime_net_bps(self) -> float:
        return self.regime_gross_bps - self.regime_cost_bps

    @property
    def global_net_bps(self) -> float:
        return self.global_gross_bps - self.global_cost_bps

    @property
    def paired_difference_bps(self) -> float:
        return self.regime_net_bps - self.global_net_bps


@dataclass(frozen=True, slots=True)
class RegimeComparisonConfig:
    trial_id: str
    preregistration_sha256: str
    predeclared_at: datetime
    trial_number: int
    trial_budget: int
    block_length_sessions: int
    bootstrap_replicates: int
    confidence_level: float = 0.95
    minimum_sessions: int = 30
    maximum_abs_return_bps: float = 100_000.0
    seed: str = "regime-vs-global-session-block-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.trial_id, str) or not self.trial_id.strip():
            raise RegimeComparisonError("predeclared trial ID is required")
        _sha(self.preregistration_sha256, "preregistration_sha256")
        _aware(self.predeclared_at, "predeclared_at")
        if (type(self.trial_number) is not int or type(self.trial_budget) is not int
                or self.trial_budget < 1 or not 1 <= self.trial_number <= self.trial_budget):
            raise RegimeComparisonError("trial number must fit the positive predeclared trial budget")
        if type(self.block_length_sessions) is not int or self.block_length_sessions < 1:
            raise RegimeComparisonError("block length must be a positive number of sessions")
        if type(self.bootstrap_replicates) is not int or self.bootstrap_replicates < 100:
            raise RegimeComparisonError("at least 100 paired block-bootstrap replicates are required")
        if self.bootstrap_replicates > 1_000_000:
            raise RegimeComparisonError("bootstrap replicate count exceeds the bounded compute budget")
        if type(self.minimum_sessions) is not int or self.minimum_sessions < 2:
            raise RegimeComparisonError("minimum session count must be at least two")
        if (not math.isfinite(self.confidence_level)
                or not 0.5 < self.confidence_level < 1
                or not math.isfinite(self.maximum_abs_return_bps)
                or self.maximum_abs_return_bps <= 0 or not self.seed.strip()):
            raise RegimeComparisonError("confidence, return bound, and deterministic seed are invalid")


@dataclass(frozen=True, slots=True)
class RegimeComparisonReport:
    trial_id: str
    preregistration_sha256: str
    trial_number: int
    trial_budget: int
    session_count: int
    regime_session_counts: dict[str, int]
    regime_policy_sha256: str
    global_policy_sha256: str
    cost_schedule_sha256: str
    mean_regime_net_bps: float
    mean_global_net_bps: float
    mean_paired_difference_bps: float
    simultaneous_confidence_level: float
    adjusted_interval_lower_bps: float
    adjusted_interval_upper_bps: float
    block_length_sessions: int
    bootstrap_replicates: int
    conclusion: str
    promotion_authorized: bool
    report_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    location = (len(ordered) - 1) * probability
    lower = int(math.floor(location))
    upper = int(math.ceil(location))
    if lower == upper:
        return ordered[lower]
    fraction = location - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def compare_regime_to_global(
    sessions: tuple[RegimePolicySession, ...], *,
    regime_policy_sha256: str, global_policy_sha256: str,
    cost_schedule_sha256: str, policy_frozen_at: datetime,
    config: RegimeComparisonConfig,
) -> RegimeComparisonReport:
    """Estimate paired net return delta with circular moving session-block bootstrap.

    The per-trial confidence level uses Bonferroni alpha ``(1-confidence)/budget``
    so the frozen experiment family has a simultaneous bound. This is a research
    comparison; the report can never authorize policy promotion or live execution.
    """
    _sha(regime_policy_sha256, "regime_policy_sha256")
    _sha(global_policy_sha256, "global_policy_sha256")
    _sha(cost_schedule_sha256, "cost_schedule_sha256")
    if regime_policy_sha256 == global_policy_sha256:
        raise RegimeComparisonError("regime and global policies must have distinct frozen identities")
    frozen_at = _aware(policy_frozen_at, "policy_frozen_at")
    predeclared_at = _aware(config.predeclared_at, "predeclared_at")
    _sha(config.preregistration_sha256, "preregistration_sha256")
    if predeclared_at > frozen_at:
        raise RegimeComparisonError("trial budget must be preregistered before policy freeze")
    if not isinstance(config, RegimeComparisonConfig):
        raise RegimeComparisonError("typed predeclared trial configuration is required")
    if not isinstance(sessions, tuple) or not sessions or any(
        not isinstance(row, RegimePolicySession) for row in sessions
    ):
        raise RegimeComparisonError("nonempty paired prospective session outcomes are required")
    ordered = tuple(sorted(sessions, key=lambda row: row.session_ordinal))
    ordinals = tuple(row.session_ordinal for row in ordered)
    if len(set(ordinals)) != len(ordinals) or tuple(sorted(ordinals)) != ordinals:
        raise RegimeComparisonError("session ordinals must be unique and chronological")
    if ordinals != tuple(range(ordinals[0], ordinals[0] + len(ordinals))):
        raise RegimeComparisonError("session sequence cannot silently omit exchange sessions")
    if len({row.session_id for row in ordered}) != len(ordered):
        raise RegimeComparisonError("each session must contribute exactly one paired portfolio outcome")
    if (len({row.regime_decision_sha256 for row in ordered}) != len(ordered)
            or len({row.global_decision_sha256 for row in ordered}) != len(ordered)):
        raise RegimeComparisonError("each policy must provide a unique frozen receipt per session")
    if any(row.decided_at < frozen_at for row in ordered):
        raise RegimeComparisonError("both policies must be frozen before the first trial decision")
    if any(abs(value) > config.maximum_abs_return_bps for row in ordered for value in
           (row.regime_net_bps, row.global_net_bps, row.paired_difference_bps)):
        raise RegimeComparisonError("paired net return exceeds the predeclared absolute bound")
    if len(ordered) < config.minimum_sessions:
        raise RegimeComparisonError("insufficient prospective sessions for the predeclared comparison")
    block = config.block_length_sessions
    if block > len(ordered):
        raise RegimeComparisonError("dependence block cannot exceed the observed session count")

    differences = [row.paired_difference_bps for row in ordered]
    mean_difference = sum(differences) / len(differences)
    alpha_per_trial = (1.0 - config.confidence_level) / config.trial_budget
    lower_probability = alpha_per_trial / 2.0
    upper_probability = 1.0 - lower_probability
    seed_text = json.dumps({
        "seed": config.seed, "trial_id": config.trial_id,
        "preregistration_sha256": config.preregistration_sha256,
        "trial_number": config.trial_number, "trial_budget": config.trial_budget,
        "policy_hashes": [regime_policy_sha256, global_policy_sha256],
        "sessions": [(row.session_id, row.source_event_sha256,
                      row.regime_net_bps, row.global_net_bps) for row in ordered],
        "block_length": block, "replicates": config.bootstrap_replicates,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False)
    rng = random.Random(int.from_bytes(hashlib.sha256(seed_text.encode()).digest()[:8], "big"))
    bootstrap_means: list[float] = []
    count = len(differences)
    for _ in range(config.bootstrap_replicates):
        sample: list[float] = []
        while len(sample) < count:
            start = rng.randrange(count)
            sample.extend(differences[(start + offset) % count] for offset in range(block))
        bootstrap_means.append(sum(sample[:count]) / count)
    lower = _quantile(bootstrap_means, lower_probability)
    upper = _quantile(bootstrap_means, upper_probability)
    conclusion = "REGIME_POLICY_OUTPERFORMS_WITHIN_DECLARED_TRIAL_FAMILY" if lower > 0 else "INCONCLUSIVE"
    counts: dict[str, int] = {}
    for row in ordered:
        counts[row.regime_id] = counts.get(row.regime_id, 0) + 1
    mean_regime = sum(row.regime_net_bps for row in ordered) / count
    mean_global = sum(row.global_net_bps for row in ordered) / count
    simultaneous_level = 1.0 - alpha_per_trial
    body = {
        "trial_id": config.trial_id, "trial_number": config.trial_number,
        "preregistration_sha256": config.preregistration_sha256,
        "predeclared_at": predeclared_at.isoformat(),
        "trial_budget": config.trial_budget, "session_count": count,
        "regime_session_counts": dict(sorted(counts.items())),
        "regime_policy_sha256": regime_policy_sha256,
        "global_policy_sha256": global_policy_sha256,
        "cost_schedule_sha256": cost_schedule_sha256,
        "mean_regime_net_bps": mean_regime,
        "mean_global_net_bps": mean_global,
        "mean_paired_difference_bps": mean_difference,
        "simultaneous_confidence_level": simultaneous_level,
        "adjusted_interval_lower_bps": lower, "adjusted_interval_upper_bps": upper,
        "block_length_sessions": block, "bootstrap_replicates": config.bootstrap_replicates,
        "conclusion": conclusion, "promotion_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return RegimeComparisonReport(
        config.trial_id, config.preregistration_sha256,
        config.trial_number, config.trial_budget, count,
        counts, regime_policy_sha256, global_policy_sha256, cost_schedule_sha256,
        mean_regime, mean_global, mean_difference,
        simultaneous_level, lower, upper, block,
        config.bootstrap_replicates, conclusion, False, digest,
    )


__all__ = [
    "RegimeComparisonConfig", "RegimeComparisonError", "RegimeComparisonReport",
    "RegimePolicySession", "compare_regime_to_global",
]
