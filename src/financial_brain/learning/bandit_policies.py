"""Research-only epsilon-greedy selection with observation-only shadow mode."""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping

from financial_brain.learning.bandit_arms import BanditArmRegistry
from financial_brain.kernel.trade_admissibility import DecisionState, TradeDecision


class BanditPolicyError(ValueError):
    """Invalid policy input or unsupported selection mode."""


class BanditRunMode(StrEnum):
    OFFLINE_BENCHMARK = "OFFLINE_BENCHMARK"
    SHADOW_OBSERVATION = "SHADOW_OBSERVATION"


@dataclass(frozen=True, slots=True)
class EpsilonGreedyDecision:
    mode: BanditRunMode
    selected_arm: str | None
    observation_candidate_arm: str | None
    behavior_probabilities: Mapping[str, float]
    observation_only: bool
    physical_execution_authorized: bool
    decision_sha256: str


@dataclass(frozen=True, slots=True)
class RiskProjectedBanditDecision:
    """Proposed bandit action projected through canonical paper trade admissibility."""

    proposed_arm: str | None
    selected_arm: str | None
    observation_candidate_arm: str | None
    behavior_probabilities: Mapping[str, float]
    blocked_reasons: Mapping[str, tuple[str, ...]]
    risk_decision_sha256: Mapping[str, str]
    risk_projection_blocked: bool
    physical_execution_authorized: bool
    decision_sha256: str


def select_arm(*, decision_id: str, proposal: EpsilonGreedyDecision,
               risk_decisions: Mapping[str, TradeDecision]) -> RiskProjectedBanditDecision:
    """Apply canonical per-arm risk verdicts and log the proposed-to-safe projection.

    Risk-denied probability mass is redirected to CASH and merged, keeping the
    post-governor behavior distribution normalized for downstream evaluation. This
    is a paper decision only; it cannot authorize a broker order.
    """
    if not isinstance(proposal, EpsilonGreedyDecision):
        raise BanditPolicyError("arm projection requires an epsilon-greedy proposal")
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise BanditPolicyError("risk-projected decision ID is required")
    if not isinstance(risk_decisions, Mapping) or any(
        not isinstance(key, str) or not isinstance(value, TradeDecision)
        for key, value in risk_decisions.items()
    ):
        raise BanditPolicyError("each proposed trade arm needs a typed canonical TradeDecision")
    if any(arm != "CASH" and arm not in risk_decisions
           for arm in proposal.behavior_probabilities):
        raise BanditPolicyError("risk decisions must cover every supported non-cash arm")

    blocked: dict[str, tuple[str, ...]] = {}
    risk_hashes: dict[str, str] = {}
    for arm, verdict in sorted(risk_decisions.items()):
        payload = {
            "state": verdict.state.value,
            "reasons": [reason.value for reason in verdict.reasons],
            "cohort_sha256": verdict.cohort_sha256,
            "expected_net_pnl_inr": (str(verdict.expected_net_pnl_inr)
                                      if verdict.expected_net_pnl_inr is not None else None),
            "uncertainty_buffer_inr": str(verdict.uncertainty_buffer_inr),
            "economic_receipt_sha256": verdict.economic_receipt_sha256,
            "is_broker_authorization": verdict.is_broker_authorization,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        risk_hashes[arm] = digest
        if verdict.state is not DecisionState.TRADE:
            reasons = tuple(reason.value for reason in verdict.reasons) or ("RISK_GOVERNOR_DENIED",)
            blocked[arm] = reasons

    projected: dict[str, float] = {}
    for arm, probability in proposal.behavior_probabilities.items():
        destination = "CASH" if arm != "CASH" and arm in blocked else arm
        projected[destination] = projected.get(destination, 0.0) + probability
    total = sum(projected.values())
    if not math.isfinite(total) or not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=1e-12):
        raise BanditPolicyError("risk projection did not preserve a normalized behavior distribution")

    proposed_arm = (proposal.selected_arm if proposal.mode is BanditRunMode.OFFLINE_BENCHMARK
                    else proposal.observation_candidate_arm)
    was_blocked = proposed_arm is not None and proposed_arm in blocked
    selected = proposal.selected_arm
    observation_candidate = proposal.observation_candidate_arm
    if proposal.mode is BanditRunMode.OFFLINE_BENCHMARK and was_blocked:
        selected = "CASH"
    elif proposal.mode is BanditRunMode.SHADOW_OBSERVATION and was_blocked:
        observation_candidate = None
    body = {
        "decision_id": decision_id, "proposal_sha256": proposal.decision_sha256,
        "proposed_arm": proposed_arm, "selected_arm": selected,
        "observation_candidate_arm": observation_candidate,
        "behavior_probabilities": projected, "blocked_reasons": blocked,
        "risk_decision_sha256": risk_hashes,
        "physical_execution_authorized": False,
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return RiskProjectedBanditDecision(
        proposed_arm, selected, observation_candidate, MappingProxyType(projected),
        MappingProxyType(blocked), MappingProxyType(risk_hashes), was_blocked,
        False, digest,
    )


def epsilon_greedy_decision(
    *, decision_id: str, registry: BanditArmRegistry,
    score_bps: Mapping[str, float], epsilon: float, seed: str,
    mode: BanditRunMode,
) -> EpsilonGreedyDecision:
    """Select offline actions or shadow observation targets from eligible arms.

    The shadow mode never emits an action to execute. It only records a candidate
    arm for passive observation; offline randomized choices are benchmark-only.
    """
    if (not isinstance(decision_id, str) or not decision_id.strip()
            or not isinstance(seed, str) or not seed.strip()):
        raise BanditPolicyError("decision ID and deterministic seed are required")
    if isinstance(epsilon, bool) or not math.isfinite(epsilon) or not 0 <= epsilon <= 1:
        raise BanditPolicyError("epsilon must be finite and in [0, 1]")
    if not isinstance(mode, BanditRunMode):
        raise BanditPolicyError("mode must be selected from the closed BanditRunMode enum")
    available = registry.available_arm_ids
    if not available:
        raise BanditPolicyError("CASH must be available as a permanent fallback")
    if any(arm not in available for arm in score_bps):
        raise BanditPolicyError("scores cannot include ineligible or unregistered arms")
    scores = {arm: score_bps.get(arm, 0.0) for arm in available}
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) for value in scores.values()):
        raise BanditPolicyError("all arm scores must be finite")

    if mode is BanditRunMode.OFFLINE_BENCHMARK:
        candidates = available
        best_score = max(scores.values())
        greedy = tuple(arm for arm in candidates if scores[arm] == best_score)
        probabilities = {
            arm: epsilon / len(candidates)
            + ((1 - epsilon) / len(greedy) if arm in greedy else 0.0)
            for arm in candidates
        }
        seed_value = int.from_bytes(hashlib.sha256(
            f"{seed}\0{decision_id}".encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed_value)
        selected = rng.choices(candidates, weights=[probabilities[arm] for arm in candidates], k=1)[0]
        observed = None
    else:
        candidates = tuple(arm for arm in available if arm != "CASH")
        if not candidates:
            selected, observed = None, None
            probabilities = {"CASH": 1.0}
        else:
            best_score = max(scores[arm] for arm in candidates)
            greedy = tuple(arm for arm in candidates if scores[arm] == best_score)
            probabilities = {
                arm: epsilon / len(candidates)
                + ((1 - epsilon) / len(greedy) if arm in greedy else 0.0)
                for arm in candidates
            }
            seed_value = int.from_bytes(hashlib.sha256(
                f"{seed}\0{decision_id}".encode("utf-8")).digest()[:8], "big")
            rng = random.Random(seed_value)
            selected = None
            observed = rng.choices(candidates, weights=[probabilities[arm] for arm in candidates], k=1)[0]

    payload = {
        "decision_id": decision_id, "mode": mode.value,
        "registry_sha256": registry.registry_sha256, "scores_bps": scores,
        "epsilon": epsilon, "seed": seed,
        "selected_arm": selected, "observation_candidate_arm": observed,
        "behavior_probabilities": probabilities,
    }
    digest = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return EpsilonGreedyDecision(
        mode, selected, observed, MappingProxyType(probabilities),
        observation_only=mode is BanditRunMode.SHADOW_OBSERVATION,
        physical_execution_authorized=False, decision_sha256=digest,
    )


__all__ = [
    "BanditPolicyError", "BanditRunMode", "EpsilonGreedyDecision",
    "RiskProjectedBanditDecision", "epsilon_greedy_decision", "select_arm",
]
