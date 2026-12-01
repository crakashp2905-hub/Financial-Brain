"""Fail-closed aggregation of agent opinions without converting consensus into evidence."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

Stance = Literal["SUPPORT", "OPPOSE", "ABSTAIN", "BLOCK"]


class DisagreementError(ValueError):
    """The specialist set is malformed or temporally inconsistent."""


@dataclass(frozen=True, slots=True)
class SpecialistOpinion:
    agent_id: str
    stance: Stance
    input_sha256: str
    as_of_utc: datetime
    evidence_ids: tuple[str, ...]
    market_data_sha256: tuple[str, ...] = ()
    safety_veto: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.agent_id, str) or not self.agent_id.strip():
            raise DisagreementError("agent_id is required")
        if self.stance not in {"SUPPORT", "OPPOSE", "ABSTAIN", "BLOCK"}:
            raise DisagreementError("unsupported specialist stance")
        for label, value in (("input_sha256", self.input_sha256),):
            if not isinstance(value, str) or len(value) != 64 or any(
                    char not in "0123456789abcdef" for char in value):
                raise DisagreementError(f"{label} must be lowercase SHA-256")
        if not isinstance(self.as_of_utc, datetime) or self.as_of_utc.tzinfo is None \
                or self.as_of_utc.utcoffset() is None:
            raise DisagreementError("opinion as-of must be timezone-aware")
        if not isinstance(self.evidence_ids, tuple) or any(
                not isinstance(value, str) or not value.strip() for value in self.evidence_ids):
            raise DisagreementError("evidence_ids must be explicit nonempty references")
        if not isinstance(self.market_data_sha256, tuple) or any(
                not isinstance(value, str) or len(value) != 64 or any(
                    char not in "0123456789abcdef" for char in value)
                for value in self.market_data_sha256):
            raise DisagreementError("market data references must be lowercase SHA-256 values")
        if not isinstance(self.safety_veto, bool):
            raise DisagreementError("safety_veto must be an explicit boolean")


def resolve_disagreement(opinions: tuple[SpecialistOpinion, ...], *,
                         decision_at_utc: datetime,
                         frozen_market_data_sha256: tuple[str, ...]) -> dict[str, object]:
    """Require review/HOLD for conflict or unsafe proposals; opinions add no market evidence."""
    if not isinstance(opinions, tuple) or not opinions:
        raise DisagreementError("a nonempty specialist opinion set is required")
    if any(not isinstance(row, SpecialistOpinion) for row in opinions):
        raise DisagreementError("all opinions must be typed SpecialistOpinion records")
    if len({row.agent_id for row in opinions}) != len(opinions):
        raise DisagreementError("each specialist may contribute only one opinion")
    if not isinstance(decision_at_utc, datetime) or decision_at_utc.tzinfo is None \
            or decision_at_utc.utcoffset() is None:
        raise DisagreementError("decision time must be timezone-aware")
    if not isinstance(frozen_market_data_sha256, tuple) or any(
            not isinstance(value, str) or len(value) != 64 or any(
                char not in "0123456789abcdef" for char in value)
            for value in frozen_market_data_sha256):
        raise DisagreementError("frozen market-data hashes must be explicit lowercase SHA-256 values")
    decision_at = decision_at_utc.astimezone(timezone.utc)
    normalized = [row.as_of_utc.astimezone(timezone.utc) for row in opinions]
    if any(stamp > decision_at for stamp in normalized):
        raise DisagreementError("future specialist opinions cannot support this decision")
    inputs = {row.input_sha256 for row in opinions}
    if len(inputs) != 1:
        status, reason = "HOLD", "SPECIALISTS_USED_DIFFERENT_FROZEN_INPUTS"
    elif any(row.safety_veto or row.stance == "BLOCK" for row in opinions):
        status, reason = "HOLD", "SPECIALIST_SAFETY_VETO"
    elif any(row.stance == "ABSTAIN" for row in opinions):
        status, reason = "HUMAN_REVIEW", "SPECIALIST_ABSTENTION"
    elif len({row.stance for row in opinions}) > 1:
        status, reason = "HUMAN_REVIEW", "SPECIALIST_STANCES_DISAGREE"
    else:
        status, reason = "RESEARCH_ONLY", "UNANIMOUS_OPINION_IS_NOT_MARKET_EVIDENCE"
    evidence_ids = sorted({item for row in opinions for item in row.evidence_ids})
    frozen_market_hashes = set(frozen_market_data_sha256)
    market_hashes = sorted({item for row in opinions for item in row.market_data_sha256
                            if item not in frozen_market_hashes})
    # Data already present in the frozen decision input is not new evidence supplied by consensus.
    empirical_increment = len(market_hashes)
    if status == "RESEARCH_ONLY" and empirical_increment == 0:
        reason = "CONSENSUS_WITHOUT_NEW_MARKET_DATA_CONTRIBUTES_ZERO_EMPIRICAL_EVIDENCE"
    body: dict[str, object] = {
        "schema": "fb.agent-disagreement-resolution.v1", "status": status,
        "reason": reason, "decision_at_utc": decision_at.isoformat(),
        "input_sha256": next(iter(inputs)) if len(inputs) == 1 else None,
        "specialist_count": len(opinions),
        "stances": {row.agent_id: row.stance for row in sorted(opinions, key=lambda item: item.agent_id)},
        "evidence_ids": evidence_ids, "new_market_data_sha256": market_hashes,
        "empirical_evidence_increment": empirical_increment,
        "physical_order_authorized": False,
    }
    body["resolution_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
