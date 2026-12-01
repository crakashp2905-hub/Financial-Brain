"""Permission-gated observation-only bandit randomization for paper research."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from types import MappingProxyType
from typing import Mapping
from zoneinfo import ZoneInfo

from financial_brain.forward_edge.data_permissions import DataPermission, DataUse
from .bandit_arms import BanditArmRegistry
from .bandit_policies import (
    BanditPolicyError,
    BanditRunMode,
    epsilon_greedy_decision,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IST = ZoneInfo("Asia/Kolkata")


class ShadowAuthorizationError(ValueError):
    """Missing, stale, out-of-scope or invalid shadow exploration authorization."""


@dataclass(frozen=True, slots=True)
class ShadowExplorationAuthorization:
    experiment_id: str
    account_scope_id: str
    allowed_arm_ids: tuple[str, ...]
    source_ids: tuple[str, ...]
    data_permissions: tuple[DataPermission, ...]
    reviewed_at: datetime
    effective_through: date
    reviewer: str
    approval_evidence_ref: str
    exploration_rationale: str
    expected_observation_count: int
    policy_sha256: str
    observation_only: bool = True

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.experiment_id, self.account_scope_id, self.reviewer,
                self.approval_evidence_ref, self.exploration_rationale)):
            raise ShadowAuthorizationError("experiment scope, review, approval, and rationale are required")
        if (not self.account_scope_id.startswith("PAPER:")
                or type(self.observation_only) is not bool or not self.observation_only):
            raise ShadowAuthorizationError("exploration authorization must be observation-only in PAPER scope")
        if not isinstance(self.allowed_arm_ids, tuple) or not self.allowed_arm_ids or any(
            not isinstance(arm, str) or not arm.strip() or arm == "CASH"
            for arm in self.allowed_arm_ids
        ) or len(set(self.allowed_arm_ids)) != len(self.allowed_arm_ids):
            raise ShadowAuthorizationError("authorized arm list must be unique, non-cash strategy IDs")
        if not isinstance(self.source_ids, tuple) or not self.source_ids or any(
            not isinstance(source, str) or not source.strip() for source in self.source_ids
        ) or len(set(self.source_ids)) != len(self.source_ids):
            raise ShadowAuthorizationError("explicit unique data sources are required")
        if not isinstance(self.data_permissions, tuple) or any(
            not isinstance(row, DataPermission) for row in self.data_permissions
        ):
            raise ShadowAuthorizationError("typed effective-dated data permissions are required")
        if not isinstance(self.reviewed_at, datetime) or self.reviewed_at.tzinfo is None:
            raise ShadowAuthorizationError("review timestamp must be timezone-aware")
        if not isinstance(self.effective_through, date):
            raise ShadowAuthorizationError("authorization expiry date is required")
        if not isinstance(self.reviewer, str) or not self.reviewer.strip():
            raise ShadowAuthorizationError("reviewer identity is required")
        if type(self.expected_observation_count) is not int or self.expected_observation_count < 1:
            raise ShadowAuthorizationError("expected observation count must be positive")
        if _SHA256.fullmatch(self.policy_sha256) is None:
            raise ShadowAuthorizationError("frozen shadow policy must be identified by SHA-256")
        object.__setattr__(self, "reviewed_at", self.reviewed_at.astimezone(timezone.utc))


@dataclass(frozen=True, slots=True)
class AuthorizedShadowDecision:
    experiment_id: str
    account_scope_id: str
    observation_candidate_arm: str | None
    behavior_probabilities: Mapping[str, float]
    authorization_sha256: str
    policy_decision_sha256: str
    source_permission_refs: tuple[str, ...]
    observation_only: bool
    physical_execution_authorized: bool
    decision_sha256: str


def select_authorized_shadow_observation(
    *, decision_id: str, decision_at: datetime, registry: BanditArmRegistry,
    score_bps: dict[str, float], epsilon: float, seed: str,
    authorization: ShadowExplorationAuthorization,
) -> AuthorizedShadowDecision:
    """Randomize only passive paper observations when review and data-use scope pass.

    Permission reviewers and evidence references attest to the relevant provider/legal
    review outside this module; this code checks that required scope exists, not whether
    an external permission claim is truthful or constitutes legal advice.
    """
    if not isinstance(authorization, ShadowExplorationAuthorization):
        raise ShadowAuthorizationError("typed shadow authorization is required")
    if not isinstance(decision_at, datetime) or decision_at.tzinfo is None:
        raise ShadowAuthorizationError("decision time must be timezone-aware")
    decided = decision_at.astimezone(timezone.utc)
    session_date = decided.astimezone(_IST).date()
    if authorization.reviewed_at > decided or session_date > authorization.effective_through:
        raise ShadowAuthorizationError("authorization is not reviewed or effective at the decision time")
    available = set(registry.available_arm_ids)
    permitted = set(authorization.allowed_arm_ids)
    if not (available - {"CASH"}) <= permitted:
        raise ShadowAuthorizationError("registry contains a strategy arm outside the reviewed shadow scope")
    missing_refs: list[str] = []
    for source_id in authorization.source_ids:
        for use in (DataUse.PAPER_SIMULATION, DataUse.PROSPECTIVE_PAPER_CAPTURE):
            if not any(row.allows(source_id=source_id, use=use, on=session_date)
                       for row in authorization.data_permissions):
                missing_refs.append(f"{source_id}:{use.value}")
    if missing_refs:
        raise ShadowAuthorizationError(
            "missing effective data-use permission: " + ",".join(sorted(missing_refs))
        )
    try:
        proposal = epsilon_greedy_decision(
            decision_id=decision_id, registry=registry, score_bps=score_bps,
            epsilon=epsilon, seed=seed, mode=BanditRunMode.SHADOW_OBSERVATION,
        )
    except BanditPolicyError as exc:
        raise ShadowAuthorizationError(f"shadow policy proposal failed: {exc}") from exc
    if proposal.selected_arm is not None or not proposal.observation_only:
        raise ShadowAuthorizationError("shadow policy must never emit a selected/tradable arm")
    permission_refs = tuple(sorted(
        f"{row.source_id}:{row.use.value}:{row.evidence_ref}:{row.reviewer}"
        for row in authorization.data_permissions
        if row.source_id in authorization.source_ids
        and row.use in {DataUse.PAPER_SIMULATION, DataUse.PROSPECTIVE_PAPER_CAPTURE}
        and row.allows(source_id=row.source_id, use=row.use, on=session_date)
    ))
    authorization_payload = {
        "experiment_id": authorization.experiment_id,
        "account_scope_id": authorization.account_scope_id,
        "allowed_arm_ids": sorted(authorization.allowed_arm_ids),
        "source_ids": sorted(authorization.source_ids),
        "permission_refs": permission_refs,
        "reviewed_at": authorization.reviewed_at.isoformat(),
        "effective_through": authorization.effective_through.isoformat(),
        "reviewer": authorization.reviewer,
        "approval_evidence_ref": authorization.approval_evidence_ref,
        "exploration_rationale": authorization.exploration_rationale,
        "expected_observation_count": authorization.expected_observation_count,
        "policy_sha256": authorization.policy_sha256,
        "registry_sha256": registry.registry_sha256,
    }
    authorization_hash = hashlib.sha256(json.dumps(
        authorization_payload, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    body = {
        "decision_id": decision_id, "decision_at": decided.isoformat(),
        "authorization_sha256": authorization_hash,
        "policy_decision_sha256": proposal.decision_sha256,
        "observation_candidate_arm": proposal.observation_candidate_arm,
        "behavior_probabilities": dict(proposal.behavior_probabilities),
        "source_permission_refs": permission_refs,
        "observation_only": True, "physical_execution_authorized": False,
    }
    decision_hash = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return AuthorizedShadowDecision(
        authorization.experiment_id, authorization.account_scope_id,
        proposal.observation_candidate_arm, MappingProxyType(dict(proposal.behavior_probabilities)),
        authorization_hash, proposal.decision_sha256, permission_refs, True, False, decision_hash,
    )


__all__ = [
    "AuthorizedShadowDecision", "ShadowAuthorizationError", "ShadowExplorationAuthorization",
    "select_authorized_shadow_observation",
]
