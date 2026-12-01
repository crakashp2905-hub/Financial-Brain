"""Versioned failure categories and evidence-aware learning for research failures."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Iterable

from .failure_memory import FailureRecord, exact_variant_sha256


class FailureTaxonomyError(ValueError):
    """A failure finding is malformed or its evidence tier cannot support its use."""


class FailureCategory(StrEnum):
    LEAKAGE = "LEAKAGE"
    IMPOSSIBLE_FILL = "IMPOSSIBLE_FILL"
    FEES = "FEES"
    MISSING_RIGHTS = "MISSING_RIGHTS"
    INVALID_NULL = "INVALID_NULL"
    OVERFIT = "OVERFIT"
    LOW_POWER = "LOW_POWER"
    REGIME_SHIFT = "REGIME_SHIFT"


@dataclass(frozen=True, slots=True)
class FailureFinding:
    failure_id: str
    family: str
    variant: dict[str, Any]
    category: FailureCategory
    explanation: str
    detection_method: str
    prevention_action: str
    result_sha256: str
    source_sha256: str
    recorded_at: datetime
    evidence_quality: str = "DIRECT"
    usable_for_repeat_penalty: bool = True
    related_failure_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("failure_id", "family", "explanation", "detection_method", "prevention_action"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise FailureTaxonomyError(f"{name} is required")
        if not isinstance(self.category, FailureCategory):
            raise FailureTaxonomyError("category must be a declared FailureCategory")
        if not isinstance(self.variant, dict) or not self.variant:
            raise FailureTaxonomyError("behavior-defining variant parameters are required")
        try:
            encoded = json.dumps(self.variant, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise FailureTaxonomyError("variant parameters must be finite canonical JSON") from exc
        if not encoded:
            raise FailureTaxonomyError("variant parameters are empty")
        for name in ("result_sha256", "source_sha256"):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) != 64 or any(
                    char not in "0123456789abcdef" for char in value):
                raise FailureTaxonomyError(f"{name} must be lowercase SHA-256")
        if self.evidence_quality not in {"DIRECT", "SUMMARY_ONLY", "INCOMPLETE"}:
            raise FailureTaxonomyError("unsupported evidence quality")
        if self.usable_for_repeat_penalty and self.evidence_quality != "DIRECT":
            raise FailureTaxonomyError("only direct evidence may affect exact-variant repeat priority")
        if not isinstance(self.recorded_at, datetime) or self.recorded_at.tzinfo is None \
                or self.recorded_at.utcoffset() is None:
            raise FailureTaxonomyError("recorded_at must be timezone-aware")
        if not isinstance(self.related_failure_ids, tuple) or any(
                not isinstance(value, str) or not value.strip() for value in self.related_failure_ids):
            raise FailureTaxonomyError("related failure references must be explicit strings")

    @property
    def variant_sha256(self) -> str:
        return exact_variant_sha256(self.family, self.variant)

    def to_memory_record(self) -> FailureRecord:
        details = {
            "taxonomy_schema": "fb.research-failure-taxonomy.v1",
            "failure_category": self.category.value,
            "detection_method": self.detection_method,
            "prevention_action": self.prevention_action,
            "variant": self.variant,
            "related_failure_ids": list(self.related_failure_ids),
        }
        mechanism = hashlib.sha256(json.dumps(
            {"family": self.family, "category": self.category.value,
             "detection_method": self.detection_method},
            sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        return FailureRecord(
            record_id=self.failure_id, family=self.family,
            variant_sha256=self.variant_sha256, mechanism_sha256=mechanism,
            reason_code=self.category.value, reason=self.explanation,
            result_sha256=self.result_sha256, source_sha256=self.source_sha256,
            recorded_at=self.recorded_at.astimezone(timezone.utc),
            evidence_quality=self.evidence_quality,
            usable_for_repeat_penalty=self.usable_for_repeat_penalty,
            details=details,
        )


def summarize_failure_taxonomy(findings: Iterable[FailureFinding]) -> dict[str, object]:
    """Summarize recorded failure categories without treating counts as causal proof."""
    rows = tuple(findings)
    if any(not isinstance(row, FailureFinding) for row in rows):
        raise FailureTaxonomyError("all taxonomy rows must be typed FailureFinding records")
    if len({row.failure_id for row in rows}) != len(rows):
        raise FailureTaxonomyError("failure IDs must be unique in a taxonomy report")
    categories = {category.value: 0 for category in FailureCategory}
    families: dict[str, Counter[str]] = defaultdict(Counter)
    usable = 0
    for row in rows:
        categories[row.category.value] += 1
        families[row.family][row.category.value] += 1
        usable += int(row.usable_for_repeat_penalty and row.evidence_quality == "DIRECT")
    body: dict[str, object] = {
        "schema": "fb.research-failure-taxonomy-report.v1",
        "finding_count": len(rows), "category_counts": categories,
        "family_category_counts": {
            family: dict(sorted(counts.items())) for family, counts in sorted(families.items())
        },
        "direct_exact_variant_penalty_eligible_count": usable,
        "interpretation": "Failure counts describe recorded evidence and are not causal or universal family rejection rates.",
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return body
