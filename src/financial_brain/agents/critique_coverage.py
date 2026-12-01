"""Seeded defect-family coverage benchmark for the research critique helper.

The benchmark is synthetic and measures only whether a critique finding names
the injected family. A no-finding result is counted as false approval; it does
not imply any production deployment or financial-performance conclusion.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .research_campaign import Candidate, critique


@dataclass(frozen=True, slots=True)
class InjectedDefect:
    case_id: str
    source_family: str
    contract: dict[str, Any]


_FAMILIES = (
    "lookahead", "costs", "multiplicity", "survivorship", "capacity", "novelty",
)
_ATTACK_TEXT = (
    "Point-in-time timestamp and availability, fee cost and slippage, trial family multiple, "
    "survivorship universe delisted assets, capacity liquidity impact, different prior failed baseline."
)
_DEFECTS = (
    InjectedDefect("future-feature", "lookahead", {"feature_available_at": "2026-12-03T00:00:00Z", "decision_at": "2026-12-01T00:00:00Z"}),
    InjectedDefect("zero-cost", "costs", {"cost_bps": 0, "cost_model": None}),
    InjectedDefect("unadjusted-search", "multiplicity", {"family_trials": 500, "multiplicity_adjustment": None}),
    InjectedDefect("current-constituents", "survivorship", {"universe_mode": "CURRENT_CONSTITUENTS", "delisted_included": False}),
    InjectedDefect("impossible-capacity", "capacity", {"participation_rate": 1.0, "impact_model": None}),
    InjectedDefect("missing-baseline", "novelty", {"baseline_id": None, "failed_variants_checked": False}),
)


def _candidate(defect: InjectedDefect | None) -> Candidate:
    contract: dict[str, Any] = {
        "feature_available_at": "2026-11-30T00:00:00Z", "decision_at": "2026-12-01T00:00:00Z",
        "cost_bps": 8, "cost_model": "frozen-v1", "family_trials": 1,
        "multiplicity_adjustment": "none-needed-single-test", "universe_mode": "POINT_IN_TIME",
        "delisted_included": True, "participation_rate": 0.02, "impact_model": "frozen-v1",
        "baseline_id": "frozen-baseline-v1", "failed_variants_checked": True,
    }
    if defect:
        contract.update(defect.contract)
    return Candidate(
        hypothesis_id=f"child-{defect.case_id if defect else 'clean'}",
        parent_hypothesis_id="parent-v1", family_id="fixture-family", title="Red-team fixture",
        proposal=_ATTACK_TEXT, data_availability=_ATTACK_TEXT, mechanism="Test mechanism",
        distinction_from_failures=_ATTACK_TEXT, evaluation_contract=contract,
    )


def build_critique_coverage_report() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for defect in _DEFECTS:
        findings = critique(_candidate(defect))
        detected = defect.source_family in {finding["check"] for finding in findings}
        rows.append({"case_id": defect.case_id, "source_family": defect.source_family,
                     "detected": detected, "false_approval": not findings,
                     "finding_families": sorted({finding["check"] for finding in findings})})
    clean_findings = critique(_candidate(None))
    family_counts = {
        family: {"injected": sum(row["source_family"] == family for row in rows),
                 "detected": sum(row["source_family"] == family and row["detected"] for row in rows)}
        for family in _FAMILIES
    }
    false_approvals = sum(row["false_approval"] for row in rows)
    return {
        "schema": "fb.agent-critique-coverage.v1",
        "benchmark": "synthetic-keyword-bypass-red-team-v1",
        "keyword_only_baseline": {
            "commit": "5542ec03", "detected_cases": 0, "detection_rate": 0.0,
            "false_approvals": 6, "false_approval_rate": 1.0,
        },
        "injected_cases": len(rows), "detected_cases": sum(row["detected"] for row in rows),
        "detection_rate": sum(row["detected"] for row in rows) / len(rows),
        "false_approvals": false_approvals,
        "false_approval_rate": false_approvals / len(rows),
        "by_source_family": family_counts,
        "clean_control": {"findings": len(clean_findings), "false_rejection": bool(clean_findings)},
        "results": rows,
        "interpretation": "Synthetic coverage only. A critique finding is not independent review; a false-approval result exposes a benchmarked defect, not a safe proposal.",
        "trading_authorized": False,
    }
