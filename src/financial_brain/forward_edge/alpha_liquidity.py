"""Flag positive alpha concentrated in contracts with weak depth evidence."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any


class AlphaLiquidityError(ValueError):
    """Invalid alpha attribution or liquidity coverage evidence."""


@dataclass(frozen=True, slots=True)
class ContractAlphaAttribution:
    instrument_id: str
    net_alpha_pnl_inr: float
    source_sha256: str


@dataclass(frozen=True, slots=True)
class ContractLiquidityEvidence:
    instrument_id: str
    scheduled_sessions: int
    quote_covered_sessions: int
    depth_covered_sessions: int
    depth_observation_count: int
    trade_observation_count: int
    evidence_class: str
    source_sha256: str


def _valid_hash(value: str) -> bool:
    return (len(value) == 64 and all(char in "0123456789abcdef" for char in value))


def build_alpha_liquidity_concentration_report(*, alpha: tuple[ContractAlphaAttribution, ...],
                                               liquidity: tuple[ContractLiquidityEvidence, ...],
                                               concentration_threshold: float = 0.50,
                                               minimum_coverage: float = 0.95,
                                               minimum_depth_observations: int = 30,
                                               minimum_trade_observations: int = 30) -> dict[str, Any]:
    """Assess alpha contribution against instrument-specific quote/depth support.

    Missing evidence is emitted as ``UNKNOWN`` for every attributed contract rather than
    dropped or imputed. This is a data-quality warning, not proof that a contract is illiquid.
    Contributions use positive net alpha P&L per instrument, and all results are descriptive.
    """
    if (not alpha or not 0 < concentration_threshold <= 1 or not 0 < minimum_coverage <= 1
            or type(minimum_depth_observations) is not int or minimum_depth_observations < 1
            or type(minimum_trade_observations) is not int or minimum_trade_observations < 1):
        raise AlphaLiquidityError("attributions and valid concentration/coverage policies are required")
    alpha_by_id: dict[str, ContractAlphaAttribution] = {}
    for attribution in alpha:
        if (not attribution.instrument_id.strip()
                or not math.isfinite(attribution.net_alpha_pnl_inr)
                or not _valid_hash(attribution.source_sha256)
                or attribution.instrument_id in alpha_by_id):
            raise AlphaLiquidityError("alpha attribution IDs, P&L or source hashes are invalid")
        alpha_by_id[attribution.instrument_id] = attribution
    liquidity_by_id: dict[str, ContractLiquidityEvidence] = {}
    for coverage in liquidity:
        if (not coverage.instrument_id.strip() or coverage.instrument_id in liquidity_by_id
                or type(coverage.scheduled_sessions) is not int or coverage.scheduled_sessions < 1
                or type(coverage.quote_covered_sessions) is not int
                or not 0 <= coverage.quote_covered_sessions <= coverage.scheduled_sessions
                or type(coverage.depth_covered_sessions) is not int
                or not 0 <= coverage.depth_covered_sessions <= coverage.scheduled_sessions
                or type(coverage.depth_observation_count) is not int or coverage.depth_observation_count < 0
                or type(coverage.trade_observation_count) is not int or coverage.trade_observation_count < 0
                or coverage.evidence_class not in {"LIVE_OBSERVED", "BROKER_RECONCILED", "SIMULATED", "FIXTURE"}
                or not _valid_hash(coverage.source_sha256)):
            raise AlphaLiquidityError("liquidity coverage IDs, counts, evidence class or source hashes are invalid")
        liquidity_by_id[coverage.instrument_id] = coverage
    unknown_ids = sorted(set(liquidity_by_id) - set(alpha_by_id))
    if unknown_ids:
        raise AlphaLiquidityError(f"liquidity evidence contains unattributed contracts: {unknown_ids}")

    positive_total = sum(max(row.net_alpha_pnl_inr, 0.0) for row in alpha)
    rows: list[dict[str, Any]] = []
    at_risk_share = 0.0
    for instrument_id, attribution in sorted(alpha_by_id.items()):
        positive = max(attribution.net_alpha_pnl_inr, 0.0)
        share = positive / positive_total if positive_total > 0 else 0.0
        evidence = liquidity_by_id.get(instrument_id)
        status = "UNKNOWN_DEPTH_EVIDENCE_MISSING"
        quote_coverage = depth_coverage = None
        observed_depth_count = observed_trade_count = 0
        evidence_class = None
        source_hash = None
        if evidence is not None:
            quote_coverage = evidence.quote_covered_sessions / evidence.scheduled_sessions
            depth_coverage = evidence.depth_covered_sessions / evidence.scheduled_sessions
            observed_depth_count = evidence.depth_observation_count
            observed_trade_count = evidence.trade_observation_count
            evidence_class = evidence.evidence_class
            source_hash = evidence.source_sha256
            if evidence.evidence_class not in {"LIVE_OBSERVED", "BROKER_RECONCILED"}:
                status = "UNVERIFIED_DEPTH_SOURCE"
            elif evidence.depth_observation_count == 0 or evidence.depth_covered_sessions == 0:
                status = "UNKNOWN_DEPTH"
            elif (quote_coverage < minimum_coverage or depth_coverage < minimum_coverage
                  or evidence.depth_observation_count < minimum_depth_observations
                  or evidence.trade_observation_count < minimum_trade_observations):
                status = "SAMPLE_SIZE_OR_COVERAGE_LIMITED"
            else:
                status = "SUFFICIENT_OBSERVED_COVERAGE"
        at_risk = status != "SUFFICIENT_OBSERVED_COVERAGE"
        if at_risk:
            at_risk_share += share
        rows.append({
            "instrument_id": instrument_id,
            "net_alpha_pnl_inr": attribution.net_alpha_pnl_inr,
            "positive_alpha_contribution_inr": positive,
            "positive_alpha_contribution_share": share,
            "liquidity_evidence_status": status,
            "quote_coverage_fraction": quote_coverage,
            "depth_coverage_fraction": depth_coverage,
            "depth_observation_count": observed_depth_count,
            "trade_observation_count": observed_trade_count,
            "evidence_class": evidence_class,
            "attribution_source_sha256": attribution.source_sha256,
            "liquidity_source_sha256": source_hash,
            "alpha_concentrated_in_weak_liquidity_evidence": bool(
                positive_total > 0 and share >= concentration_threshold and at_risk),
        })
    status = ("NO_POSITIVE_ALPHA_TO_ASSESS" if positive_total <= 0 else
              "FLAG_ALPHA_CONCENTRATED_IN_UNKNOWN_OR_LIMITED_LIQUIDITY_EVIDENCE"
              if at_risk_share >= concentration_threshold else
              "NO_CONCENTRATION_FLAG_AT_CONFIGURED_THRESHOLD")
    body: dict[str, Any] = {
        "schema": "fb.alpha-liquidity-concentration.v1", "contracts": rows,
        "summary": {"contract_count": len(rows), "positive_alpha_total_inr": positive_total,
                    "alpha_share_with_unknown_or_limited_liquidity_evidence": at_risk_share,
                    "concentration_threshold": concentration_threshold,
                    "minimum_coverage": minimum_coverage,
                    "minimum_depth_observations": minimum_depth_observations,
                    "minimum_trade_observations": minimum_trade_observations,
                    "assessment": status},
        "limitations": ["MISSING_DEPTH_IS_UNKNOWN_NOT_ZERO_LIQUIDITY",
                        "CALLER_SUPPLIED_COVERAGE_AND_ATTRIBUTION_NOT_INDEPENDENTLY_AUTHENTICATED",
                        "POSITIVE_PNL_CONTRIBUTION_IS_DESCRIPTIVE_NOT_CAUSAL_ALPHA",
                        "NO_CAPACITY_OR_STRATEGY_PROMOTION_INFERENCE"],
        "promotion_inference_allowed": False,
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
