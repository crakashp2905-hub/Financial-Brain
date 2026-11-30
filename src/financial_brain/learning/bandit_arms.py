"""Finite bandit arm catalogue with unconditional cash and explicit desk eligibility."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from types import MappingProxyType


class BanditArmError(ValueError):
    """Bandit arm catalogue or eligibility evidence is invalid."""


CORE_ARM_IDS = ("CASH", "H005", "H003", "P3")


@dataclass(frozen=True, slots=True)
class ArmEligibility:
    arm_id: str
    eligible: bool
    reason_code: str
    eligibility_receipt_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.arm_id, str) or not self.arm_id.strip():
            raise BanditArmError("arm ID is required")
        if type(self.eligible) is not bool or not self.reason_code.strip():
            raise BanditArmError("eligibility and reason code are required")
        if self.eligibility_receipt_sha256 is not None and re.fullmatch(
                r"[0-9a-f]{64}", self.eligibility_receipt_sha256) is None:
            raise BanditArmError("eligibility receipt must be a lowercase SHA-256")
        if self.arm_id == "CASH" and not self.eligible:
            raise BanditArmError("CASH must always remain an available arm")
        if self.arm_id != "CASH" and self.eligible and self.eligibility_receipt_sha256 is None:
            raise BanditArmError("trade-capable eligible arms require a validated eligibility receipt")


@dataclass(frozen=True, slots=True)
class BanditArmRegistry:
    core_eligibility: tuple[ArmEligibility, ...]
    external_eligibility: tuple[ArmEligibility, ...] = ()

    def __post_init__(self) -> None:
        core_ids = [row.arm_id for row in self.core_eligibility]
        if len(core_ids) != len(set(core_ids)) or set(core_ids) != set(CORE_ARM_IDS):
            raise BanditArmError("core arm registry must contain CASH, H005, H003, and P3 exactly once")
        external_ids = [row.arm_id for row in self.external_eligibility]
        if (len(external_ids) != len(set(external_ids))
                or any(identifier in CORE_ARM_IDS or not identifier.startswith("EXTERNAL:")
                       for identifier in external_ids)):
            raise BanditArmError("external arms need unique EXTERNAL:<desk> identities")
        if any(row.eligible and row.eligibility_receipt_sha256 is None
               for row in self.external_eligibility):
            raise BanditArmError("externally eligible desks require explicit eligibility receipts")

    @property
    def available_arm_ids(self) -> tuple[str, ...]:
        """Cash plus eligible core arms and externally eligible desks; no arm is forced."""
        rows = (*self.core_eligibility, *self.external_eligibility)
        return tuple(sorted(row.arm_id for row in rows if row.eligible))

    @property
    def eligibility_reasons(self):
        return MappingProxyType({row.arm_id: row.reason_code
                                 for row in (*self.core_eligibility, *self.external_eligibility)})

    @property
    def registry_sha256(self) -> str:
        rows = sorted((row.arm_id, row.eligible, row.reason_code,
                       row.eligibility_receipt_sha256)
                      for row in (*self.core_eligibility, *self.external_eligibility))
        return hashlib.sha256(json.dumps(rows, separators=(",", ":"),
                               ensure_ascii=False).encode("utf-8")).hexdigest()


__all__ = ["ArmEligibility", "BanditArmError", "BanditArmRegistry", "CORE_ARM_IDS"]
