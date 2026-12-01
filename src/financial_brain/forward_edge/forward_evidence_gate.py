"""Release-blocking gate for frozen prospective paper evidence.

The gate reports evidence readiness only. It never grants broker access or authorizes
capital. Every input is expected to be a source-hashed, independently reviewable record.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any

from financial_brain.forward_edge.custody import (
    CustodyStatus,
    Receipt,
    TrustRoot,
    classify_custody,
)

class ForwardEvidenceGateError(ValueError):
    """Malformed preregistration or prospective evidence input."""


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PROFIT_INTEGRITY_CHECKS = (
    "no_unclosed_economic_exposures",
    "cash_reconciled",
    "no_fabricated_closes",
    "order_outcomes_known",
    "broker_permissions_valid",
)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _sha(value: Any, field: str) -> str | None:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        return None
    return value


def _report_digest_valid(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    expected = _sha(value.get("report_sha256"), "report_sha256")
    return expected is not None and expected == _digest(
        {key: item for key, item in value.items() if key != "report_sha256"})


def _profit_integrity_report_valid(value: Any) -> tuple[bool, list[str]]:
    """Check that every profit-integrity control is explicitly clear and source-linked.

    This validates report structure and checksums, not the truth of caller-supplied source data.
    """
    if not isinstance(value, dict):
        return False, ["profit integrity report is missing"]
    issues: list[str] = []
    checks, counts, source_hashes = (
        value.get("checks"), value.get("counts"), value.get("source_sha256"))
    if value.get("schema") != "fb.profit-integrity-report.v1":
        issues.append("profit integrity report schema is invalid")
    for label, mapping in (("checks", checks), ("incident counts", counts),
                           ("source digests", source_hashes)):
        if not isinstance(mapping, dict) or set(mapping) != set(_PROFIT_INTEGRITY_CHECKS):
            issues.append(f"profit integrity report must contain every required {label}")
    if isinstance(checks, dict) and set(checks) == set(_PROFIT_INTEGRITY_CHECKS):
        failed = sorted(key for key, result in checks.items() if result is not True)
        if failed:
            issues.append(f"profit integrity controls failed or unverified: {failed}")
    if isinstance(counts, dict) and set(counts) == set(_PROFIT_INTEGRITY_CHECKS):
        invalid = sorted(key for key, count in counts.items() if type(count) is not int or count != 0)
        if invalid:
            issues.append(f"profit integrity incident counts are nonzero or invalid: {invalid}")
    if isinstance(source_hashes, dict) and set(source_hashes) == set(_PROFIT_INTEGRITY_CHECKS):
        invalid = sorted(key for key, digest in source_hashes.items()
                         if _sha(digest, f"source_sha256.{key}") is None)
        if invalid:
            issues.append(f"profit integrity source digests are missing or invalid: {invalid}")
    if not _report_digest_valid(value):
        issues.append("profit integrity report checksum is missing or invalid")
    return not issues, issues


def evaluate_forward_evidence_gate(*, plan: dict[str, Any] | None,
                                   sessions: list[dict[str, Any]] | None,
                                   attribution: dict[str, Any] | None,
                                   benchmark: dict[str, Any] | None,
                                   unresolved_monetary_invariants: list[dict[str, Any]] | None = None,
                                   profit_integrity_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return RED unless evidence is complete and no unresolved monetary invariant exists.

    ``None`` means incident state was not audited and therefore fails closed. An explicit
    empty list is affirmative evidence that the incident register was checked and clear.
    """
    checks: dict[str, bool] = {
        "frozen_plan_valid": False,
        "all_expected_sessions_present_and_clean": False,
        "all_sessions_independently_attested": False,
        "attribution_complete_and_reconciled": False,
        "benchmark_superiority_observed": False,
        "monetary_invariants_resolved": False,
        "profit_integrity_verified": False,
    }
    issues: list[str] = []
    if unresolved_monetary_invariants is None:
        issues.append("monetary invariant incident register has not been audited")
    elif not isinstance(unresolved_monetary_invariants, list):
        issues.append("monetary invariant incident register is malformed")
    elif unresolved_monetary_invariants:
        ids = []
        valid_register = True
        for incident in unresolved_monetary_invariants:
            if (not isinstance(incident, dict) or not isinstance(incident.get("incident_id"), str)
                    or not incident["incident_id"].strip()
                    or not isinstance(incident.get("invariant"), str) or not incident["invariant"].strip()
                    or incident.get("resolved") is not False):
                valid_register = False
                break
            ids.append(incident["incident_id"])
        if not valid_register:
            issues.append("monetary invariant register must contain unresolved, identified incidents only")
        else:
            issues.append(f"unresolved monetary invariants block release: {sorted(set(ids))[:10]}")
    else:
        checks["monetary_invariants_resolved"] = True
    integrity_valid, integrity_issues = _profit_integrity_report_valid(profit_integrity_report)
    checks["profit_integrity_verified"] = integrity_valid
    issues.extend(integrity_issues)
    expected_dates: list[str] = []
    benchmark_id: str | None = None
    if not isinstance(plan, dict):
        issues.append("frozen evidence-window plan is missing")
    else:
        plan_body = {key: value for key, value in plan.items() if key != "plan_sha256"}
        frozen = _timestamp(plan.get("frozen_at_utc"))
        try:
            first_session = date.fromisoformat(plan["first_eligible_session"])
            raw_dates = plan["expected_sessions"]
            if not isinstance(raw_dates, list) or not raw_dates:
                raise ValueError("expected_sessions must be a non-empty list")
            parsed_dates = [date.fromisoformat(item) for item in raw_dates]
            minimum = plan["minimum_sessions"]
            benchmark_id = plan["benchmark_id"]
            strategy_sha256 = plan["strategy_sha256"]
            cohort_id = plan["cohort_id"]
            calendar_sha256 = plan["market_calendar_sha256"]
            raw_roots = plan["trusted_custody_roots"]
            if not isinstance(raw_roots, list) or not raw_roots:
                raise ValueError("trusted_custody_roots must be non-empty")
            trust_roots: dict[tuple[str, str], TrustRoot] = {}
            for root in raw_roots:
                if not isinstance(root, dict):
                    raise ValueError("custody trust root must be an object")
                provider_id, key_id, public_key_b64 = (
                    root.get("provider_id"), root.get("key_id"), root.get("public_key_b64"))
                if not all(isinstance(value, str) and value.strip()
                           for value in (provider_id, key_id, public_key_b64)):
                    raise ValueError("custody trust root identity and key are required")
                assert isinstance(provider_id, str)
                assert isinstance(key_id, str)
                assert isinstance(public_key_b64, str)
                identity = (provider_id, key_id)
                if identity in trust_roots:
                    raise ValueError("duplicate custody trust root")
                trust_roots[identity] = TrustRoot(provider_id, key_id, public_key_b64)
            dates_valid = (parsed_dates == sorted(set(parsed_dates))
                           and len(parsed_dates) >= 60
                           and type(minimum) is int and minimum >= 60
                           and len(parsed_dates) >= minimum
                           and parsed_dates[0] >= first_session)
            freeze_valid = (frozen is not None and frozen.date() < first_session
                            and all(frozen.date() < item for item in parsed_dates))
            plan_valid = (dates_valid and freeze_valid and isinstance(benchmark_id, str)
                          and bool(benchmark_id.strip())
                          and isinstance(cohort_id, str) and bool(cohort_id.strip())
                          and _sha(strategy_sha256, "strategy_sha256") is not None
                          and _sha(calendar_sha256, "market_calendar_sha256") is not None
                          and _sha(plan.get("plan_sha256"), "plan_sha256") == _digest(plan_body))
            if not plan_valid:
                issues.append("frozen plan hash, date order, freeze time, sample floor or benchmark is invalid")
            else:
                checks["frozen_plan_valid"] = True
                expected_dates = [item.isoformat() for item in parsed_dates]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            issues.append(f"frozen evidence-window plan is malformed: {exc}")

    expected_set = set(expected_dates)
    observed: dict[str, dict[str, Any]] = {}
    session_rows = sessions if isinstance(sessions, list) else []
    for row in session_rows:
        if not isinstance(row, dict) or not isinstance(row.get("session_date"), str):
            issues.append("malformed session evidence row")
            continue
        session_date = row["session_date"]
        if session_date in observed:
            issues.append(f"duplicate session evidence for {session_date}")
        observed[session_date] = row
    if checks["frozen_plan_valid"]:
        missing = sorted(expected_set - set(observed))
        extra = sorted(set(observed) - expected_set)
        dirty = sorted(day for day, row in observed.items()
                       if day in expected_set and row.get("clean_session") is not True)
        valid_raw = all(_sha(observed[day].get("raw_audit_sha256"), "raw_audit_sha256")
                        is not None for day in expected_dates if day in observed)
        custody_valid = True
        for day in expected_dates:
            session_row = observed.get(day)
            if session_row is None:
                custody_valid = False
                continue
            receipt_data = session_row.get("custody_receipt")
            if not isinstance(receipt_data, dict):
                custody_valid = False
                continue
            decision_at = _timestamp(session_row.get("decision_at_utc"))
            entry_at = _timestamp(session_row.get("entry_earliest_at_utc"))
            anchored_at = _timestamp(receipt_data.get("anchored_at_utc"))
            try:
                provider_id = receipt_data.get("provider_id")
                key_id = receipt_data.get("key_id")
                digest_sha256 = receipt_data.get("digest_sha256")
                signature_b64 = receipt_data.get("signature_b64")
                if (not all(isinstance(value, str) for value in
                            (provider_id, key_id, digest_sha256, signature_b64))
                        or anchored_at is None):
                    raise ValueError("custody receipt fields are invalid")
                assert isinstance(provider_id, str)
                assert isinstance(key_id, str)
                assert isinstance(digest_sha256, str)
                assert isinstance(signature_b64, str)
                receipt = Receipt(
                    provider_id=provider_id, key_id=key_id,
                    digest_sha256=digest_sha256, anchored_at_utc=anchored_at,
                    signature_b64=signature_b64)
                custody_status = (classify_custody(
                    manifest_sha256=session_row["raw_audit_sha256"], decision_at_utc=decision_at,
                    entry_earliest_at_utc=entry_at, receipt=receipt, trust_roots=trust_roots)
                    if decision_at is not None and entry_at is not None else CustodyStatus.CONFLICTED)
            except (KeyError, TypeError, ValueError, AttributeError):
                custody_status = CustodyStatus.UNVERIFIED
            if custody_status is not CustodyStatus.VERIFIED:
                custody_valid = False
        checks["all_expected_sessions_present_and_clean"] = not missing and not extra and not dirty
        checks["all_sessions_independently_attested"] = (
            not missing and valid_raw and custody_valid and all(
                observed[day].get("strategy_sha256") == strategy_sha256
                and observed[day].get("cohort_id") == cohort_id
                and observed[day].get("evidence_tier") == "ATTESTED_FORWARD"
                for day in expected_dates if day in observed))
        if missing:
            issues.append(f"expected future sessions are missing: {missing[:10]}")
        if extra:
            issues.append(f"unplanned session observations are present: {extra[:10]}")
        if dirty:
            issues.append(f"sessions are not clean/reconciled: {dirty[:10]}")
        if not valid_raw or not checks["all_sessions_independently_attested"]:
            issues.append("every expected session requires a raw-audit digest and valid pinned Ed25519 custody receipt")
    else:
        issues.append("session evidence cannot qualify without a valid frozen plan")

    if isinstance(attribution, dict) and expected_dates:
        attr_dates = attribution.get("session_dates")
        checks["attribution_complete_and_reconciled"] = (
            attr_dates == expected_dates
            and attribution.get("strategy_sha256") == strategy_sha256
            and attribution.get("cohort_id") == cohort_id
            and attribution.get("complete") is True
            and attribution.get("ledger_reconciled") is True
            and _report_digest_valid(attribution)
        )
    if not checks["attribution_complete_and_reconciled"]:
        issues.append("complete ledger-reconciled attribution for the exact frozen window is missing")

    if isinstance(benchmark, dict) and expected_dates:
        benchmark_dates = benchmark.get("session_dates")
        lower_cash = _finite_number(benchmark.get("cash_alpha_lower_bound"))
        lower_risk_matched = _finite_number(benchmark.get("risk_matched_alpha_lower_bound"))
        checks["benchmark_superiority_observed"] = (
            benchmark.get("benchmark_id") == benchmark_id
            and benchmark.get("strategy_sha256") == strategy_sha256
            and benchmark.get("cohort_id") == cohort_id
            and benchmark_dates == expected_dates
            and lower_cash is not None and lower_cash > 0
            and lower_risk_matched is not None and lower_risk_matched > 0
            and benchmark.get("independent_receipts_verified") is True
            and benchmark.get("evidence_tier") == "INDEPENDENT_FORWARD"
            and _report_digest_valid(benchmark)
        )
    if not checks["benchmark_superiority_observed"]:
        issues.append("positive independent-forward lower bounds against cash and risk-matched benchmark are missing")

    ready = all(checks.values())
    body = {
        "schema": "fb.forward-evidence-release-gate.v1",
        "status": "GREEN_REVIEW_REQUIRED" if ready else "RED",
        "release_blocked": not ready,
        "trading_authorized": False,
        "promotion_allowed": False,
        "benchmark_id": benchmark_id,
        "profit_claim_eligible": ready,
        "expected_session_count": len(expected_dates),
        "observed_expected_session_count": sum(day in observed for day in expected_dates),
        "checks": checks,
        "issues": issues,
    }
    return body | {"report_sha256": _digest(body)}


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    import math
    return float(value) if math.isfinite(value) else None
