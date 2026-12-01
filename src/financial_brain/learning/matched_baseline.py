"""Matched-cohort evaluation for deterministic paper baselines."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Mapping

from financial_brain.learning.baselines import (
    BaselineEpisodeResult, DeterministicBaseline, run_baseline_episode,
)
from financial_brain.learning.pomdp import PolicyChoice, RealizedTransition, TradingObservation


class MatchedBaselineError(ValueError):
    """The requested baseline comparison is not apples-to-apples."""


BaselineStepper = Callable[[TradingObservation, PolicyChoice], tuple[RealizedTransition, bool]]


@dataclass(frozen=True, slots=True)
class PolicyEpisodeResult:
    policy_id: str
    episode_id: str
    result: BaselineEpisodeResult


@dataclass(frozen=True, slots=True)
class MatchedBaselineReport:
    cohort_id: str
    simulator_id: str
    portfolio_size_inr: Decimal
    unresolved_fill_policy_id: str
    protocol_sha256: str
    results: tuple[PolicyEpisodeResult, ...]


def _information_sha(observation: TradingObservation) -> str:
    """Hash common exogenous information while excluding policy-dependent account state."""
    full = observation.payload()
    payload = {
        key: full[key] for key in (
            "observed_at_utc", "market_features", "remaining_time_seconds", "data_health",
            "model_uncertainty", "evidence",
        )
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run_matched_baseline_cohort(
    *, cohort_id: str, policies: Mapping[str, DeterministicBaseline],
    episodes: tuple[TradingObservation, ...], portfolio_size_inr: Decimal,
    simulator_id: str, unresolved_fill_policy_id: str, stepper: BaselineStepper,
    maximum_steps: int,
) -> MatchedBaselineReport:
    """Run policies on identical episode starts, capital, information, and stepper.

    The caller supplies one deterministic shared paper stepper that applies the
    same fill and unresolved-fill rules to every policy run. Observation paths
    are recorded and compared per episode; a policy-dependent market-data path
    invalidates the report. Account state may differ because it is an outcome.
    """
    if not cohort_id.strip() or not simulator_id.strip() or not unresolved_fill_policy_id.strip():
        raise MatchedBaselineError("cohort, simulator, and unresolved-fill identities are required")
    if not isinstance(portfolio_size_inr, Decimal) or not portfolio_size_inr.is_finite() \
            or portfolio_size_inr <= 0:
        raise MatchedBaselineError("portfolio size must be a positive Decimal")
    if len(policies) < 2 or not episodes or not callable(stepper):
        raise MatchedBaselineError("matched comparison needs multiple policies, episodes, and stepper")
    if len({episode.observation_id for episode in episodes}) != len(episodes):
        raise MatchedBaselineError("episode initial observation IDs must be unique")
    for episode in episodes:
        if episode.cash_inr != portfolio_size_inr or any(
                quantity != 0 for quantity in episode.holdings.values()):
            raise MatchedBaselineError("all episodes must start flat with the same declared capital")
    for policy_id, policy in policies.items():
        if not policy_id.strip() or policy.baseline_id != policy_id:
            raise MatchedBaselineError("policy keys must match immutable baseline IDs")
    if type(maximum_steps) is not int or maximum_steps < 1:
        raise MatchedBaselineError("maximum_steps must be a positive integer")

    protocol = {
        "cohort_id": cohort_id, "simulator_id": simulator_id,
        "portfolio_size_inr": str(portfolio_size_inr),
        "unresolved_fill_policy_id": unresolved_fill_policy_id,
        "policy_ids": sorted(policies),
        "episode_initial_states": sorted(
            (episode.observation_id, episode.state_sha256) for episode in episodes
        ),
        "maximum_steps": maximum_steps,
    }
    protocol_sha = hashlib.sha256(json.dumps(
        protocol, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()

    results: list[PolicyEpisodeResult] = []
    paths: dict[tuple[str, str], list[str]] = {}
    for policy_id, policy in sorted(policies.items()):
        for episode in episodes:
            observed: list[str] = []

            def recording_stepper(state: TradingObservation, choice: PolicyChoice,
                                  records: list[str] = observed) -> tuple[RealizedTransition, bool]:
                records.append(_information_sha(state))
                return stepper(state, choice)

            result = run_baseline_episode(
                policy=policy, simulator_id=simulator_id,
                initial_observation=episode, stepper=recording_stepper,
                maximum_steps=maximum_steps,
            )
            paths[(policy_id, episode.observation_id)] = observed
            results.append(PolicyEpisodeResult(policy_id, episode.observation_id, result))
    for episode in episodes:
        signatures = [paths[(policy_id, episode.observation_id)] for policy_id in sorted(policies)]
        if any(path != signatures[0] for path in signatures[1:]):
            raise MatchedBaselineError(
                f"available market information diverged across policies in episode {episode.observation_id}"
            )
    return MatchedBaselineReport(
        cohort_id, simulator_id, portfolio_size_inr, unresolved_fill_policy_id,
        protocol_sha, tuple(results),
    )


__all__ = [
    "MatchedBaselineError", "MatchedBaselineReport", "PolicyEpisodeResult",
    "run_matched_baseline_cohort",
]
