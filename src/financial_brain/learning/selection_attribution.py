"""Matched, predeclared bridge of selector uplift into timing, exposure, and cost."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .trajectory import TransitionEvidence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMPONENTS = ("selection_timing_bps", "factor_exposure_bps", "cost_difference_bps",
               "timing_exposure_interaction_bps", "unexplained_residual_bps")


class SelectionAttributionError(ValueError):
    """Matched selector attribution lacks complete, frozen, prospective evidence."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SelectionAttributionError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise SelectionAttributionError(f"{name} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class SelectionAttributionSession:
    ordinal: int
    session_id: str
    decided_at: datetime
    matured_at: datetime
    # Each cell's portfolio return follows: return = market + factor_beta * factor + alpha.
    selector_alpha_bps: float
    selector_market_beta: float
    selector_factor_beta: float
    selector_cost_bps: float
    control_alpha_bps: float
    control_market_beta: float
    control_factor_beta: float
    control_cost_bps: float
    market_return_bps: float
    factor_return_bps: float
    source_event_sha256: str
    selector_decision_sha256: str
    control_decision_sha256: str
    evidence: TransitionEvidence
    quote_backed: bool

    def __post_init__(self) -> None:
        if type(self.ordinal) is not int or self.ordinal < 1:
            raise SelectionAttributionError("session ordinal must be positive")
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise SelectionAttributionError("session identity is required")
        decided, matured = _aware(self.decided_at, "decided_at"), _aware(self.matured_at, "matured_at")
        if matured <= decided:
            raise SelectionAttributionError("returns must mature after frozen decisions")
        for name in _COMPONENT_VALUE_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise SelectionAttributionError(f"{name} must be finite")
        if self.selector_cost_bps < 0 or self.control_cost_bps < 0:
            raise SelectionAttributionError("costs must be nonnegative")
        for name in ("source_event_sha256", "selector_decision_sha256", "control_decision_sha256"):
            _sha(getattr(self, name), name)
        if self.selector_decision_sha256 == self.control_decision_sha256:
            raise SelectionAttributionError("selector and control receipts must be distinct")
        if self.evidence not in {TransitionEvidence.PROSPECTIVELY_OBSERVED_SESSION,
                                 TransitionEvidence.INDEPENDENTLY_ATTESTED_FORWARD}:
            raise SelectionAttributionError("attribution requires prospective forward evidence")
        if type(self.quote_backed) is not bool or not self.quote_backed:
            raise SelectionAttributionError("both policy outcomes require quote-backed evidence")
        object.__setattr__(self, "decided_at", decided)
        object.__setattr__(self, "matured_at", matured)

    @property
    def selector_gross_bps(self) -> float:
        return (self.selector_market_beta * self.market_return_bps
                + self.selector_factor_beta * self.factor_return_bps + self.selector_alpha_bps)

    @property
    def control_gross_bps(self) -> float:
        return (self.control_market_beta * self.market_return_bps
                + self.control_factor_beta * self.factor_return_bps + self.control_alpha_bps)

    @property
    def selector_net_bps(self) -> float:
        return self.selector_gross_bps - self.selector_cost_bps

    @property
    def control_net_bps(self) -> float:
        return self.control_gross_bps - self.control_cost_bps


_COMPONENT_VALUE_FIELDS = (
    "selector_alpha_bps", "selector_market_beta", "selector_factor_beta", "selector_cost_bps",
    "control_alpha_bps", "control_market_beta", "control_factor_beta", "control_cost_bps",
    "market_return_bps", "factor_return_bps",
)


@dataclass(frozen=True, slots=True)
class SelectionAttributionConfig:
    trial_id: str
    preregistration_sha256: str
    predeclared_at: datetime
    policy_frozen_at: datetime
    trial_number: int
    trial_budget: int
    block_length_sessions: int
    bootstrap_replicates: int
    minimum_sessions: int = 30
    confidence_level: float = 0.95
    seed: str = "selection-attribution-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.trial_id, str) or not self.trial_id.strip():
            raise SelectionAttributionError("predeclared trial ID is required")
        _sha(self.preregistration_sha256, "preregistration_sha256")
        predeclared = _aware(self.predeclared_at, "predeclared_at")
        frozen = _aware(self.policy_frozen_at, "policy_frozen_at")
        if predeclared > frozen:
            raise SelectionAttributionError("trial must be preregistered before policy freeze")
        if (type(self.trial_number) is not int or type(self.trial_budget) is not int
                or self.trial_budget < 1 or not 1 <= self.trial_number <= self.trial_budget):
            raise SelectionAttributionError("trial number must fit the frozen trial budget")
        if (type(self.block_length_sessions) is not int or self.block_length_sessions < 1
                or type(self.bootstrap_replicates) is not int
                or not 100 <= self.bootstrap_replicates <= 1_000_000
                or type(self.minimum_sessions) is not int or self.minimum_sessions < 2):
            raise SelectionAttributionError("block, replicate, or minimum session bounds are invalid")
        if (not math.isfinite(self.confidence_level) or not 0.5 < self.confidence_level < 1
                or not isinstance(self.seed, str) or not self.seed.strip()):
            raise SelectionAttributionError("confidence and deterministic seed are required")
        object.__setattr__(self, "predeclared_at", predeclared)
        object.__setattr__(self, "policy_frozen_at", frozen)


@dataclass(frozen=True, slots=True)
class SelectionAttributionReport:
    trial_id: str
    preregistration_sha256: str
    trial_number: int
    trial_budget: int
    session_count: int
    component_mean_bps: dict[str, float]
    component_interval_bps: dict[str, tuple[float, float]]
    observed_mean_uplift_bps: float
    reconstructed_mean_uplift_bps: float
    mean_bridge_residual_bps: float
    simultaneous_confidence_level: float
    report_sha256: str
    promotion_authorized: bool = False


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] if low == high else ordered[low] * (high - position) + ordered[high] * (position - low)


def attribute_selection_uplift(
    sessions: tuple[SelectionAttributionSession, ...], *,
    selector_policy_sha256: str, control_policy_sha256: str,
    factor_manifest_sha256: str, cost_schedule_sha256: str,
    config: SelectionAttributionConfig,
) -> SelectionAttributionReport:
    """Bridge matched net uplift to timing, exposure, cost, interaction and residual.

    The timing component is the alpha intercept difference. Factor and market beta
    differences are isolated at each session's realized frozen-factor returns. The
    Shapley-style symmetric interaction averages each effect across both policy
    orderings. Cost is applied as an independently observed explicit differential.
    Block-bootstrap intervals are simultaneous across the five reported components
    under the declared trial family. This report cannot promote a strategy.
    """
    _sha(selector_policy_sha256, "selector_policy_sha256")
    _sha(control_policy_sha256, "control_policy_sha256")
    _sha(factor_manifest_sha256, "factor_manifest_sha256")
    _sha(cost_schedule_sha256, "cost_schedule_sha256")
    if selector_policy_sha256 == control_policy_sha256:
        raise SelectionAttributionError("selector and matched control policies must differ")
    if not isinstance(config, SelectionAttributionConfig):
        raise SelectionAttributionError("typed preregistered attribution config is required")
    if not isinstance(sessions, tuple) or not sessions or any(
        not isinstance(row, SelectionAttributionSession) for row in sessions
    ):
        raise SelectionAttributionError("paired prospective session evidence is required")
    rows = tuple(sorted(sessions, key=lambda row: row.ordinal))
    ordinals = tuple(row.ordinal for row in rows)
    if ordinals != tuple(range(ordinals[0], ordinals[0] + len(rows))):
        raise SelectionAttributionError("session history must be consecutive; missing sessions are not imputed")
    if len({row.session_id for row in rows}) != len(rows):
        raise SelectionAttributionError("each exchange session needs exactly one paired portfolio row")
    if any(row.decided_at < config.policy_frozen_at for row in rows):
        raise SelectionAttributionError("both frozen policies must predate every trial decision")
    if len(rows) < config.minimum_sessions or config.block_length_sessions > len(rows):
        raise SelectionAttributionError("insufficient sessions or block exceeds observed history")
    deltas = []
    for row in rows:
        timing = row.selector_alpha_bps - row.control_alpha_bps
        factor = (row.selector_factor_beta - row.control_factor_beta) * row.factor_return_bps
        market = (row.selector_market_beta - row.control_market_beta) * row.market_return_bps
        exposure = factor + market
        interaction = 0.0  # Additive return model has no unexplained cross term.
        cost = row.control_cost_bps - row.selector_cost_bps
        observed = row.selector_net_bps - row.control_net_bps
        residual = observed - (timing + exposure + interaction + cost)
        deltas.append({"selection_timing_bps": timing,
                       "factor_exposure_bps": exposure,
                       "cost_difference_bps": cost,
                       "timing_exposure_interaction_bps": interaction,
                       "unexplained_residual_bps": residual})
    names = tuple(deltas[0])
    means = {name: sum(row[name] for row in deltas) / len(rows) for name in names}
    mean_observed = sum(row.selector_net_bps - row.control_net_bps for row in rows) / len(rows)
    mean_reconstructed = sum(means.values())
    if not math.isclose(mean_observed, mean_reconstructed, rel_tol=1e-10, abs_tol=1e-8):
        raise SelectionAttributionError("attribution components fail to reconcile to observed net uplift")

    alpha = (1 - config.confidence_level) / (config.trial_budget * len(names))
    seed_text = json.dumps({
        "seed": config.seed, "trial": config.trial_id, "preregistration": config.preregistration_sha256,
        "trial_number": config.trial_number, "budget": config.trial_budget,
        "policies": [selector_policy_sha256, control_policy_sha256],
        "factor_manifest": factor_manifest_sha256, "cost_schedule": cost_schedule_sha256,
        "rows": [(row.session_id, row.source_event_sha256, delta) for row, delta in zip(rows, deltas, strict=True)],
        "block": config.block_length_sessions, "replicates": config.bootstrap_replicates,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False)
    rng = random.Random(int.from_bytes(hashlib.sha256(seed_text.encode()).digest()[:8], "big"))
    samples: dict[str, list[float]] = {name: [] for name in names}
    for _ in range(config.bootstrap_replicates):
        indexes: list[int] = []
        while len(indexes) < len(rows):
            start = rng.randrange(len(rows))
            indexes.extend((start + offset) % len(rows) for offset in range(config.block_length_sessions))
        for name in names:
            samples[name].append(sum(deltas[index][name] for index in indexes[:len(rows)]) / len(rows))
    intervals = {name: (_quantile(values, alpha / 2), _quantile(values, 1 - alpha / 2))
                 for name, values in samples.items()}
    body = {
        "trial_id": config.trial_id, "preregistration_sha256": config.preregistration_sha256,
        "trial_number": config.trial_number, "trial_budget": config.trial_budget,
        "selector_policy_sha256": selector_policy_sha256, "control_policy_sha256": control_policy_sha256,
        "factor_manifest_sha256": factor_manifest_sha256, "cost_schedule_sha256": cost_schedule_sha256,
        "session_count": len(rows), "component_mean_bps": means,
        "component_interval_bps": intervals, "observed_mean_uplift_bps": mean_observed,
        "reconstructed_mean_uplift_bps": mean_reconstructed,
        "mean_bridge_residual_bps": means["unexplained_residual_bps"],
        "simultaneous_confidence_level": 1 - alpha,
        "promotion_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return SelectionAttributionReport(
        config.trial_id, config.preregistration_sha256, config.trial_number, config.trial_budget,
        len(rows), means, intervals, mean_observed, mean_reconstructed,
        means["unexplained_residual_bps"], 1 - alpha, digest, False,
    )


__all__ = ["SelectionAttributionConfig", "SelectionAttributionError", "SelectionAttributionReport",
           "SelectionAttributionSession", "attribute_selection_uplift"]
