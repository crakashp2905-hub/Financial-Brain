"""Fail-closed cross-asset exposure gate for index-option paper entries.

The caller must supply point-in-time, source-linked delta/beta/sector/look-through vectors.
This module validates and aggregates them against limits frozen into the paper-session config;
missing cross-market coverage never becomes zero exposure.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from financial_brain.portfolio.cross_desk_overlap import (
    ExposureOverlapError,
    InstrumentLookthrough,
    UnresolvedPositionExposure,
    exposure_book_from_canonical_snapshot,
)


class IndexPortfolioRiskError(ValueError):
    """Invalid policy/evidence or unavailable aggregate index portfolio risk."""


_SHA = re.compile(r"^[0-9a-f]{64}$")


def _decimal(value: Any, label: str, *, nonnegative: bool = False) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value):
        raise IndexPortfolioRiskError(f"{label} must be a canonical decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise IndexPortfolioRiskError(f"{label} is invalid") from exc
    if not result.is_finite() or (nonnegative and result < 0):
        raise IndexPortfolioRiskError(f"{label} must be finite and non-negative")
    return result


def _timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise IndexPortfolioRiskError(f"{label} timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise IndexPortfolioRiskError(f"{label} timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise IndexPortfolioRiskError(f"{label} timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def _canonical_key(value: Any) -> bool:
    if not isinstance(value, str) or value != value.strip().upper() or any(char.isspace() for char in value):
        return False
    namespace, separator, name = value.partition(":")
    return bool(separator and namespace and name)


@dataclass(frozen=True)
class IndexPortfolioRiskVerdict:
    allowed: bool
    reason_codes: tuple[str, ...]
    policy_id: str
    policy_sha256: str
    evidence_sha256: str
    as_of_utc: str
    total_gross_inr: str
    unresolved_gross_inr: str
    exposures_after_inr: dict[str, dict[str, str]]
    source_refs: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "fb.index-portfolio-risk-verdict.v1", "allowed": self.allowed,
            "reason_codes": list(self.reason_codes), "policy_id": self.policy_id,
            "policy_sha256": self.policy_sha256, "evidence_sha256": self.evidence_sha256,
            "as_of_utc": self.as_of_utc, "total_gross_inr": self.total_gross_inr,
            "unresolved_gross_inr": self.unresolved_gross_inr,
            "exposures_after_inr": self.exposures_after_inr,
            "source_refs": list(self.source_refs),
        }


def evaluate_index_portfolio_risk(*, policy: Mapping[str, Any], evidence: Mapping[str, Any],
                                  decision_at: datetime) -> IndexPortfolioRiskVerdict:
    """Check aggregate net/gross factor exposure and current total exposure for a paper entry.

    Policy schema is ``fb.index-cross-asset-risk-policy.v1`` with explicit per-key net/gross
    limits, required keys, maximum total/unresolved gross and evidence freshness. Evidence
    contains current and candidate vectors, gross notional, source references and timestamps;
    its content hash is recomputed before any limits are evaluated.
    """
    if decision_at.tzinfo is None or decision_at.utcoffset() is None:
        raise IndexPortfolioRiskError("candidate decision time must be timezone-aware")
    policy_fields = {"schema", "policy_id", "max_age_ms", "max_total_gross_inr",
                     "max_unresolved_gross_inr", "required_keys", "limits_inr"}
    if set(policy) != policy_fields or policy.get("schema") != "fb.index-cross-asset-risk-policy.v1":
        raise IndexPortfolioRiskError("session lacks the strict frozen cross-asset risk policy")
    policy_id = policy.get("policy_id")
    max_age_ms = policy.get("max_age_ms")
    if not isinstance(policy_id, str) or not policy_id.strip() or type(max_age_ms) is not int or max_age_ms < 0:
        raise IndexPortfolioRiskError("frozen risk policy identity or age limit is invalid")
    required_keys = policy.get("required_keys")
    limits = policy.get("limits_inr")
    if (not isinstance(required_keys, list) or not required_keys or
            any(not _canonical_key(key) for key in required_keys) or
            len(required_keys) != len(set(required_keys)) or not isinstance(limits, dict) or
            not set(required_keys).issubset(limits)):
        raise IndexPortfolioRiskError("policy must enumerate required capped canonical exposure keys")
    parsed_limits: dict[str, tuple[Decimal, Decimal]] = {}
    for key, cap in limits.items():
        if not _canonical_key(key) or not isinstance(cap, dict) or set(cap) != {
                "max_abs_net_inr", "max_gross_inr"}:
            raise IndexPortfolioRiskError("each exposure key requires explicit absolute-net and gross caps")
        parsed_limits[key] = (
            _decimal(cap["max_abs_net_inr"], f"{key} max_abs_net_inr", nonnegative=True),
            _decimal(cap["max_gross_inr"], f"{key} max_gross_inr", nonnegative=True),
        )
    max_total = _decimal(policy.get("max_total_gross_inr"), "max_total_gross_inr", nonnegative=True)
    max_unresolved = _decimal(policy.get("max_unresolved_gross_inr"),
                              "max_unresolved_gross_inr", nonnegative=True)

    expected_evidence_fields = {
        "schema", "as_of_utc", "observed_at_utc", "received_at_utc", "available_at_utc",
        "current_net_exposures_inr", "current_gross_exposures_inr",
        "candidate_net_exposures_inr", "candidate_gross_exposures_inr",
        "current_total_gross_inr", "candidate_total_gross_inr", "unresolved_gross_inr",
        "portfolio_snapshot_sha256", "candidate_risk_source_sha256", "source_refs",
        "evidence_sha256",
    }
    if set(evidence) != expected_evidence_fields or evidence.get("schema") != "fb.index-cross-asset-risk-evidence.v1":
        raise IndexPortfolioRiskError("cross-asset exposure evidence is incomplete or has unexpected fields")
    body = {key: value for key, value in evidence.items() if key != "evidence_sha256"}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                   allow_nan=False).encode("utf-8")).hexdigest()
    if evidence.get("evidence_sha256") != digest:
        raise IndexPortfolioRiskError("cross-asset exposure evidence hash does not verify")
    for key in ("portfolio_snapshot_sha256", "candidate_risk_source_sha256"):
        if not isinstance(evidence[key], str) or not _SHA.fullmatch(evidence[key]):
            raise IndexPortfolioRiskError(f"{key} must be lowercase SHA-256")
    source_refs = evidence.get("source_refs")
    if (not isinstance(source_refs, list) or not source_refs or
            any(not isinstance(ref, str) or not ref.strip() for ref in source_refs)):
        raise IndexPortfolioRiskError("cross-asset evidence needs non-empty source references")
    decision_utc = decision_at.astimezone(timezone.utc)
    as_of = _timestamp(evidence.get("as_of_utc"), "exposure as-of")
    observed = _timestamp(evidence.get("observed_at_utc"), "exposure observation")
    received = _timestamp(evidence.get("received_at_utc"), "exposure receipt")
    available = _timestamp(evidence.get("available_at_utc"), "exposure availability")
    age_ms = (decision_utc - available).total_seconds() * 1000
    if observed > received or received > available or available > decision_utc or age_ms > max_age_ms:
        raise IndexPortfolioRiskError("cross-asset evidence is future-dated or stale")
    if as_of > available:
        raise IndexPortfolioRiskError("portfolio exposure as-of follows its availability clock")
    if (decision_utc - as_of).total_seconds() * 1000 > max_age_ms:
        raise IndexPortfolioRiskError("portfolio exposure snapshot is stale at the candidate decision")

    maps: dict[str, dict[str, Decimal]] = {}
    for name in ("current_net_exposures_inr", "current_gross_exposures_inr",
                 "candidate_net_exposures_inr", "candidate_gross_exposures_inr"):
        raw = evidence.get(name)
        if not isinstance(raw, dict):
            raise IndexPortfolioRiskError(f"{name} must be a canonical exposure map")
        if any(not _canonical_key(key) for key in raw):
            raise IndexPortfolioRiskError(f"{name} contains a non-canonical exposure key")
        maps[name] = {key: _decimal(value, f"{name}[{key}]", nonnegative=name.endswith("gross_exposures_inr"))
                      for key, value in raw.items()}
        if len(maps[name]) != len(raw):
            raise IndexPortfolioRiskError(f"{name} contains an invalid exposure key")
    needed = set(required_keys)
    if any(not needed.issubset(maps[name]) for name in maps):
        raise IndexPortfolioRiskError("current book or candidate exposure lacks a required key")
    if any(key not in parsed_limits for exposure_map in maps.values() for key in exposure_map):
        raise IndexPortfolioRiskError("exposure evidence contains a key without a frozen cap")
    net_after: dict[str, Decimal] = {}
    gross_after: dict[str, Decimal] = {}
    for key in parsed_limits:
        current_net = maps["current_net_exposures_inr"].get(key, Decimal(0))
        current_gross = maps["current_gross_exposures_inr"].get(key, Decimal(0))
        candidate_net = maps["candidate_net_exposures_inr"].get(key, Decimal(0))
        candidate_gross = maps["candidate_gross_exposures_inr"].get(key, Decimal(0))
        if current_gross < abs(current_net) or candidate_gross < abs(candidate_net):
            raise IndexPortfolioRiskError(f"gross exposure understates absolute net exposure for {key}")
        net_after[key] = current_net + candidate_net
        gross_after[key] = current_gross + candidate_gross
    current_total = _decimal(evidence["current_total_gross_inr"], "current_total_gross_inr", nonnegative=True)
    candidate_total = _decimal(evidence["candidate_total_gross_inr"], "candidate_total_gross_inr", nonnegative=True)
    unresolved = _decimal(evidence["unresolved_gross_inr"], "unresolved_gross_inr", nonnegative=True)
    total = current_total + candidate_total + unresolved
    reasons: list[str] = []
    for key, (max_abs_net, max_gross) in parsed_limits.items():
        if abs(net_after[key]) > max_abs_net:
            reasons.append(f"NET_CAP:{key}")
        if gross_after[key] > max_gross:
            reasons.append(f"GROSS_CAP:{key}")
    if total > max_total:
        reasons.append("TOTAL_GROSS_CAP")
    if unresolved > max_unresolved:
        reasons.append("UNRESOLVED_EXPOSURE_CAP")
    return IndexPortfolioRiskVerdict(
        allowed=not reasons, reason_codes=tuple(sorted(reasons)), policy_id=policy_id,
        policy_sha256=hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode("utf-8")).hexdigest(),
        evidence_sha256=digest, as_of_utc=as_of.isoformat(), total_gross_inr=str(total),
        unresolved_gross_inr=str(unresolved),
        exposures_after_inr={key: {"net": str(net_after[key]), "gross": str(gross_after[key])}
                             for key in sorted(parsed_limits)},
        source_refs=tuple(sorted(set(source_refs))),
    )


def seal_index_portfolio_risk_evidence(body: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalize caller evidence and attach its integrity digest before route validation."""
    normalized = dict(body)
    if "evidence_sha256" in normalized:
        raise IndexPortfolioRiskError("evidence hash is derived and cannot be caller supplied")
    try:
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise IndexPortfolioRiskError("risk evidence must be finite canonical JSON") from exc
    normalized = json.loads(encoded)
    normalized["evidence_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return normalized


def build_index_portfolio_risk_evidence(*, current_snapshot: Mapping[str, object],
                                        current_snapshot_sha256: str,
                                        current_lookthrough: Mapping[tuple[str, str], InstrumentLookthrough],
                                        candidate_exposure: InstrumentLookthrough,
                                        candidate_quantity: int,
                                        candidate_total_gross_inr: str,
                                        candidate_risk_source_sha256: str,
                                        observed_at_utc: datetime,
                                        received_at_utc: datetime,
                                        available_at_utc: datetime,
                                        unresolved_legacy: Mapping[str, UnresolvedPositionExposure] | None = None,
                                        sleeve_ids: frozenset[str] | None = None) -> dict[str, Any]:
    """Build sealed route evidence from a canonical account snapshot and sourced look-through.

    Candidate components are signed INR delta/factor exposures per contract. Candidate gross
    notional is separately supplied from the same source package because factor vectors can
    overlap and must not be summed to estimate instrument notional. The caller must provide
    the hash of the exact canonical snapshot object and a separately sealed candidate-risk
    package hash; this function checks snapshot content integrity before deriving exposure.
    """
    if not isinstance(current_snapshot, Mapping):
        raise IndexPortfolioRiskError("canonical portfolio snapshot is required")
    if not isinstance(current_snapshot_sha256, str) or not _SHA.fullmatch(current_snapshot_sha256):
        raise IndexPortfolioRiskError("canonical portfolio snapshot hash must be lowercase SHA-256")
    if not isinstance(candidate_risk_source_sha256, str) or not _SHA.fullmatch(candidate_risk_source_sha256):
        raise IndexPortfolioRiskError("candidate risk source hash must be lowercase SHA-256")
    try:
        encoded_snapshot = json.dumps(current_snapshot, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False, default=str).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise IndexPortfolioRiskError("canonical snapshot is not finite canonical JSON") from exc
    if hashlib.sha256(encoded_snapshot).hexdigest() != current_snapshot_sha256:
        raise IndexPortfolioRiskError("canonical portfolio snapshot hash does not verify")
    if not isinstance(candidate_exposure, InstrumentLookthrough):
        raise IndexPortfolioRiskError("candidate needs sourced instrument look-through")
    if isinstance(candidate_quantity, bool) or not isinstance(candidate_quantity, int) or candidate_quantity <= 0:
        raise IndexPortfolioRiskError("candidate quantity must be a positive integer contract count")
    try:
        as_of = _timestamp(current_snapshot.get("as_of"), "portfolio snapshot as-of")
        book = exposure_book_from_canonical_snapshot(
            "index-route-current", current_snapshot, as_of=as_of,
            lookthrough=current_lookthrough, unresolved_legacy=unresolved_legacy,
            sleeve_ids=sleeve_ids,
        )
    except (ExposureOverlapError, TypeError, ValueError) as exc:
        raise IndexPortfolioRiskError(f"canonical portfolio exposures cannot be resolved: {exc}") from exc
    candidate_net: dict[str, Decimal] = {}
    candidate_gross: dict[str, Decimal] = {}
    source_refs = set(book.source_refs)
    for component in candidate_exposure.components:
        if component.available_at > _timestamp(available_at_utc.isoformat(), "availability"):
            raise IndexPortfolioRiskError("candidate exposure component was unavailable at the route evidence clock")
        net = Decimal(component.inr_per_unit) * candidate_quantity
        candidate_net[component.key] = candidate_net.get(component.key, Decimal(0)) + net
        candidate_gross[component.key] = candidate_gross.get(component.key, Decimal(0)) + abs(net)
        source_refs.add(component.source_ref)
    candidate_unresolved = Decimal(candidate_exposure.unresolved_gross_inr_per_unit) * candidate_quantity
    if candidate_exposure.unresolved_source_ref:
        source_refs.add(candidate_exposure.unresolved_source_ref)
    current_net = book.net_exposures_inr
    current_gross = book.gross_exposures_by_key_inr
    positions = current_snapshot.get("positions")
    if not isinstance(positions, list):
        raise IndexPortfolioRiskError("canonical portfolio snapshot lacks position rows")
    current_instrument_gross = Decimal(0)
    for row in positions:
        if not isinstance(row, dict):
            raise IndexPortfolioRiskError("canonical portfolio snapshot contains a malformed position")
        if sleeve_ids is not None and str(row.get("sleeve_id")) not in sleeve_ids:
            continue
        try:
            quantity = Decimal(str(row.get("quantity")))
            mark = Decimal(str(row.get("mark")))
            multiplier = Decimal(str(row.get("multiplier")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise IndexPortfolioRiskError("canonical position gross cannot be derived") from exc
        if not all(value.is_finite() for value in (quantity, mark, multiplier)) or mark <= 0 or multiplier <= 0:
            raise IndexPortfolioRiskError("canonical position gross requires finite quantity and positive mark/multiplier")
        current_instrument_gross += abs(quantity) * mark * multiplier
    keys = set(current_net) | set(current_gross) | set(candidate_net) | set(candidate_gross)
    if not keys:
        raise IndexPortfolioRiskError("risk evidence contains no sourced current or candidate exposure keys")
    expanded = {
        "schema": "fb.index-cross-asset-risk-evidence.v1",
        "as_of_utc": as_of.isoformat(),
        "observed_at_utc": _timestamp(observed_at_utc.isoformat(), "observation").isoformat(),
        "received_at_utc": _timestamp(received_at_utc.isoformat(), "receipt").isoformat(),
        "available_at_utc": _timestamp(available_at_utc.isoformat(), "availability").isoformat(),
        "current_net_exposures_inr": {key: str(current_net.get(key, Decimal(0))) for key in sorted(keys)},
        "current_gross_exposures_inr": {key: str(current_gross.get(key, Decimal(0))) for key in sorted(keys)},
        "candidate_net_exposures_inr": {key: str(candidate_net.get(key, Decimal(0))) for key in sorted(keys)},
        "candidate_gross_exposures_inr": {key: str(candidate_gross.get(key, Decimal(0))) for key in sorted(keys)},
        "current_total_gross_inr": str(current_instrument_gross),
        "candidate_total_gross_inr": candidate_total_gross_inr,
        "unresolved_gross_inr": str(book.unresolved_gross_exposure_inr + candidate_unresolved),
        "portfolio_snapshot_sha256": current_snapshot_sha256,
        "candidate_risk_source_sha256": candidate_risk_source_sha256,
        "source_refs": sorted(source_refs),
    }
    return seal_index_portfolio_risk_evidence(expanded)


__all__ = ["IndexPortfolioRiskError", "IndexPortfolioRiskVerdict", "evaluate_index_portfolio_risk",
           "seal_index_portfolio_risk_evidence", "build_index_portfolio_risk_evidence"]
