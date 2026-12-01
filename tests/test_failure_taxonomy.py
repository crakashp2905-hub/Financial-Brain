from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import pytest

from financial_brain.research.failure_memory import FailureMemory
from financial_brain.research.failure_taxonomy import (
    FailureCategory,
    FailureFinding,
    FailureTaxonomyError,
    summarize_failure_taxonomy,
)


AT = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
SOURCE = hashlib.sha256(b"failure-source").hexdigest()
RESULT = hashlib.sha256(b"failure-result").hexdigest()


def finding(identifier: str, category: FailureCategory = FailureCategory.FEES,
            *, quality: str = "DIRECT", penalty: bool = True, family: str = "intraday",
            variant: dict[str, object] | None = None) -> FailureFinding:
    return FailureFinding(identifier, family, variant or {"entry": "breakout", "period": 5}, category,
                          "observed failure under frozen contract", "frozen test cohort",
                          "include all execution fees in the objective", RESULT, SOURCE, AT,
                          quality, penalty)


def test_all_required_failure_categories_are_versioned_and_reported():
    rows = tuple(finding(f"failure-{index}", category,
                         quality="SUMMARY_ONLY" if index == 0 else "DIRECT",
                         penalty=index != 0)
                 for index, category in enumerate(FailureCategory))
    report = summarize_failure_taxonomy(rows)
    assert report["finding_count"] == len(FailureCategory)
    assert set(report["category_counts"]) == {category.value for category in FailureCategory}
    assert report["category_counts"]["FEES"] == 1
    assert report["direct_exact_variant_penalty_eligible_count"] == len(FailureCategory) - 1
    assert len(report["report_sha256"]) == 64


def test_taxonomy_flows_into_existing_exact_variant_failure_memory(tmp_path):
    direct = finding("direct-1", FailureCategory.IMPOSSIBLE_FILL)
    summary = finding("summary-1", FailureCategory.LEAKAGE,
                      quality="SUMMARY_ONLY", penalty=False, variant={"entry": "mean-reversion", "period": 5})
    with FailureMemory(tmp_path / "failures.sqlite") as memory:
        memory.record(direct.to_memory_record())
        memory.record(summary.to_memory_record())
        assert memory.penalty(direct.variant_sha256) == 0.5
        assert memory.reasons(direct.variant_sha256)[0]["reason_code"] == "IMPOSSIBLE_FILL"
        assert memory.penalty(summary.variant_sha256) == 1.0
        assert memory.audit()


def test_low_quality_evidence_cannot_apply_a_repeat_penalty():
    with pytest.raises(FailureTaxonomyError, match="only direct evidence"):
        finding("summary", quality="INCOMPLETE", penalty=True)


def test_nonfinite_variant_and_duplicate_report_ids_are_rejected():
    with pytest.raises(FailureTaxonomyError, match="finite canonical JSON"):
        FailureFinding("bad", "family", {"threshold": float("nan")}, FailureCategory.OVERFIT,
                       "explanation", "method", "prevention", RESULT, SOURCE, AT)
    with pytest.raises(FailureTaxonomyError, match="unique"):
        summarize_failure_taxonomy((finding("duplicate"), finding("duplicate", FailureCategory.OVERFIT)))
