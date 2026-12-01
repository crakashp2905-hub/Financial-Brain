"""Canonical, strict snapshot of a paper research decision.

This is an integrity contract, not independent proof of when a decision existed.
Quantities and fractional returns are decimal strings to avoid cross-language
floating-point serialization drift. No live-order fields or credentials belong here.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any


class ManifestError(ValueError):
    pass


TOP_V1 = {"schema", "day", "decision_id", "author", "strategy_sha256", "model_sha256",
       "data_sha256", "universe_sha256", "picks_sha256", "calendar_sha256",
       "cost_model_sha256", "risk_limits_sha256", "decision_at_utc",
       "entry_earliest_at_utc", "exit_scheduled_at_utc", "data_watermark_at_utc",
       "exchange_session_id", "holding_sessions", "benchmark_id",
       "capital_inr", "predicted_return_fraction", "predicted_cost_fraction", "forecast",
       "selections", "exclusions", "sources", "no_trade_reasons"}
TOP = TOP_V1 | {"feature_ids",
       "feature_schema_sha256", "feature_evidence"}
RISK_FIELDS = {"expected_tail_loss_fraction", "tail_loss_uncertainty_fraction",
               "risk_budget_fraction", "tail_risk_evidence_sha256"}
TOP_V3 = TOP | RISK_FIELDS
SELECTION = {"lineage", "symbol", "weight_fraction", "quantity"}
EXCLUSION = {"lineage", "reason"}
SOURCE = {"source_id", "sha256", "published_at_utc", "received_at_utc", "available_at_utc"}
FEATURE_EVIDENCE = {"feature_id", "feature_version", "definition_sha256", "status",
                    "evaluated_at_utc", "observed_at_utc", "available_at_utc",
                    "value_sha256", "source_hashes", "missing_reason"}
FEATURE_SOURCE = {"source_id", "sha256"}
FORECAST = {"p10_fraction", "p50_fraction", "p90_fraction", "probability_exceeds_cost"}
DECIMAL = re.compile(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$")
SHA = re.compile(r"^[0-9a-f]{64}$")


def _fields(value: Any, expected: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise ManifestError(f"{label}: missing or unexpected fields")
    return value


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 or value.strip() != value:
        raise ManifestError(f"invalid {label}")
    return value


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ManifestError(f"invalid {label}")
    return value


def _fraction(value: Any, label: str, *, nonnegative: bool = False) -> Decimal:
    if not isinstance(value, str) or not DECIMAL.fullmatch(value):
        raise ManifestError(f"{label} must be a decimal string")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ManifestError(f"invalid {label}") from exc
    if not number.is_finite() or (nonnegative and number < 0):
        raise ManifestError(f"invalid {label}")
    return number


def _utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str):
        raise ManifestError(f"invalid {label}")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ManifestError(f"invalid {label}") from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ManifestError(f"{label} lacks timezone")
    return instant.astimezone(timezone.utc)


def canonical_bytes(value: dict) -> bytes:
    """Validate and serialize a full decision, with order-independent member lists."""
    if not isinstance(value, dict):
        raise ManifestError("manifest: missing or unexpected fields")
    schema = value.get("schema")
    if schema == "fb.decision.v1":
        data = dict(_fields(value, TOP_V1, "manifest"))
    elif schema == "fb.decision.v2":
        data = dict(_fields(value, TOP, "manifest"))
    elif schema == "fb.decision.v3":
        data = dict(_fields(value, TOP_V3, "manifest"))
    else:
        raise ManifestError("unsupported manifest schema")
    for key in ("decision_id", "author", "benchmark_id", "exchange_session_id"):
        _name(data[key], key)
    for key in ("strategy_sha256", "model_sha256", "data_sha256", "universe_sha256", "picks_sha256",
                "calendar_sha256", "cost_model_sha256", "risk_limits_sha256"):
        _sha(data[key], key)
    try:
        day = datetime.strptime(data["day"], "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise ManifestError("invalid decision day") from exc
    decision = _utc(data["decision_at_utc"], "decision_at_utc")
    entry = _utc(data["entry_earliest_at_utc"], "entry_earliest_at_utc")
    exit_at = _utc(data["exit_scheduled_at_utc"], "exit_scheduled_at_utc")
    watermark = _utc(data["data_watermark_at_utc"], "data_watermark_at_utc")
    if entry <= decision or exit_at <= entry or decision.astimezone(timezone.utc).date() < day:
        raise ManifestError("decision/entry ordering is invalid")
    if watermark > decision:
        raise ManifestError("data watermark is after decision")
    if isinstance(data["holding_sessions"], bool) or not isinstance(data["holding_sessions"], int) or data["holding_sessions"] < 1:
        raise ManifestError("invalid holding_sessions")
    _fraction(data["predicted_return_fraction"], "predicted return")
    capital = _fraction(data["capital_inr"], "capital", nonnegative=True)
    if capital <= 0:
        raise ManifestError("capital must be positive")
    cost = _fraction(data["predicted_cost_fraction"], "predicted cost", nonnegative=True)
    if cost >= 1:
        raise ManifestError("predicted cost must be fractional")
    forecast = _fields(data["forecast"], FORECAST, "forecast")
    p10, p50, p90 = (_fraction(forecast[key], key) for key in
                     ("p10_fraction", "p50_fraction", "p90_fraction"))
    probability = _fraction(forecast["probability_exceeds_cost"], "probability", nonnegative=True)
    if p10 > p50 or p50 > p90 or probability > 1:
        raise ManifestError("invalid forecast distribution")
    if not all(isinstance(data[key], list) for key in ("selections", "exclusions", "sources", "no_trade_reasons")):
        raise ManifestError("selection, exclusion, source and abstention fields must be lists")
    weight = Decimal(0)
    for item in data["selections"]:
        _fields(item, SELECTION, "selection")
        _name(item["lineage"], "lineage")
        _name(item["symbol"], "symbol")
        w = _fraction(item["weight_fraction"], "weight", nonnegative=True)
        if w <= 0 or w > 1 or isinstance(item["quantity"], bool) or not isinstance(item["quantity"], int) or item["quantity"] < 1:
            raise ManifestError("invalid selection weight or quantity")
        weight += w
    if weight > 1 or len({x["lineage"] for x in data["selections"]}) != len(data["selections"]):
        raise ManifestError("overallocated or duplicate security lineage")
    for item in data["exclusions"]:
        _fields(item, EXCLUSION, "exclusion")
        _name(item["lineage"], "excluded lineage")
        _name(item["reason"], "exclusion reason")
    if len({x["lineage"] for x in data["exclusions"]}) != len(data["exclusions"]):
        raise ManifestError("duplicate exclusion")
    if {x["lineage"] for x in data["selections"]} & {x["lineage"] for x in data["exclusions"]}:
        raise ManifestError("selected and excluded lineage overlap")
    for reason in data["no_trade_reasons"]:
        _name(reason, "no-trade reason")
    if len(set(data["no_trade_reasons"])) != len(data["no_trade_reasons"]):
        raise ManifestError("duplicate no-trade reason")
    if not data["selections"] and not data["no_trade_reasons"]:
        raise ManifestError("cash decision requires an abstention reason")
    for item in data["sources"]:
        _fields(item, SOURCE, "source")
        _name(item["source_id"], "source ID")
        _sha(item["sha256"], "source digest")
        published = _utc(item["published_at_utc"], "publication")
        received = _utc(item["received_at_utc"], "receipt")
        available = _utc(item["available_at_utc"], "availability")
        if published > received or received > available or available > decision:
            raise ManifestError("source was unavailable at decision time")
    if not data["sources"] or len({x["source_id"] for x in data["sources"]}) != len(data["sources"]):
        raise ManifestError("missing or duplicate sources")
    latest_source = max(_utc(item["available_at_utc"], "availability") for item in data["sources"])
    if watermark < latest_source:
        raise ManifestError("data watermark predates a decision source")

    if schema == "fb.decision.v3":
        tail_loss = _fraction(data["expected_tail_loss_fraction"], "expected tail-loss fraction",
                              nonnegative=True)
        tail_uncertainty = _fraction(data["tail_loss_uncertainty_fraction"],
                                     "tail-loss uncertainty fraction", nonnegative=True)
        risk_budget = _fraction(data["risk_budget_fraction"], "risk budget fraction", nonnegative=True)
        _sha(data["tail_risk_evidence_sha256"], "tail-risk evidence hash")
        if tail_loss > 1 or tail_uncertainty > 1 or not 0 < risk_budget <= 1:
            raise ManifestError("tail-risk estimate, uncertainty and budget must be fractions in [0, 1]")
    if schema in {"fb.decision.v2", "fb.decision.v3"}:
        # The feature ID list is the frozen policy input contract. Every declared
        # input must have a point-in-time availability record, including explicit
        # missingness when the policy could not observe it.
        feature_ids = data["feature_ids"]
        evidence = data["feature_evidence"]
        if (not isinstance(feature_ids, list) or not feature_ids or
                any(not isinstance(value, str) or not value.strip() for value in feature_ids) or
                len(set(feature_ids)) != len(feature_ids)):
            raise ManifestError("feature_ids must be a nonempty, unique list of policy inputs")
        if feature_ids != sorted(feature_ids):
            raise ManifestError("feature_ids must be sorted for deterministic policy comparison")
        if not isinstance(evidence, list) or not evidence:
            raise ManifestError("feature_evidence must cover every policy input")
        definitions: dict[str, tuple[str, str]] = {}
        source_map = {row["source_id"]: row["sha256"] for row in data["sources"]}
        for item in evidence:
            _fields(item, FEATURE_EVIDENCE, "feature evidence")
            feature_id = _name(item["feature_id"], "feature ID")
            version = _name(item["feature_version"], "feature version")
            definition_sha = _sha(item["definition_sha256"], "feature definition hash")
            if feature_id in definitions:
                raise ManifestError("duplicate feature evidence")
            definitions[feature_id] = (version, definition_sha)
            evaluated_at = _utc(item["evaluated_at_utc"], "feature evaluation")
            if evaluated_at > decision:
                raise ManifestError("feature was evaluated after the decision")
            if item["status"] == "AVAILABLE":
                observed_at = _utc(item["observed_at_utc"], "feature observation")
                available_at = _utc(item["available_at_utc"], "feature availability")
                if observed_at > available_at or available_at > evaluated_at:
                    raise ManifestError("feature availability clocks are out of order")
                _sha(item["value_sha256"], "feature value hash")
                if item["missing_reason"] is not None:
                    raise ManifestError("available feature cannot have a missing reason")
                hashes = item["source_hashes"]
                if not isinstance(hashes, list) or not hashes:
                    raise ManifestError("available feature requires source hashes")
                referenced: set[str] = set()
                for source in hashes:
                    _fields(source, FEATURE_SOURCE, "feature source")
                    source_id = _name(source["source_id"], "feature source ID")
                    source_hash = _sha(source["sha256"], "feature source hash")
                    if source_id in referenced or source_map.get(source_id) != source_hash:
                        raise ManifestError("feature source must match a unique manifest source")
                    referenced.add(source_id)
                source_clock = max(_utc(row["available_at_utc"], "source availability")
                                   for row in data["sources"] if row["source_id"] in referenced)
                if source_clock > available_at:
                    raise ManifestError("feature was available before one of its source records")
            elif item["status"] == "MISSING":
                if (item["observed_at_utc"] is not None or item["available_at_utc"] is not None
                        or item["value_sha256"] is not None or item["source_hashes"] != []):
                    raise ManifestError("missing feature cannot claim an observed value or source")
                _name(item["missing_reason"], "missing feature reason")
            else:
                raise ManifestError("feature status must be AVAILABLE or MISSING")
        if set(feature_ids) != set(definitions):
            raise ManifestError("feature evidence IDs must exactly cover the frozen feature_ids list")
        if data["feature_schema_sha256"] != feature_schema_digest(evidence):
            raise ManifestError("feature schema hash does not match declared policy inputs")

    for key, sort_key in (("selections", "lineage"), ("exclusions", "lineage"), ("sources", "source_id")):
        data[key] = sorted((dict(row) for row in data[key]), key=lambda row: row[sort_key])
    if schema in {"fb.decision.v2", "fb.decision.v3"}:
        data["feature_ids"] = sorted(feature_ids)
        data["feature_evidence"] = sorted((dict(row) for row in evidence), key=lambda row: row["feature_id"])
        for item in data["feature_evidence"]:
            item["evaluated_at_utc"] = _utc(item["evaluated_at_utc"], "feature evaluation").isoformat().replace("+00:00", "Z")
            if item["status"] == "AVAILABLE":
                for key in ("observed_at_utc", "available_at_utc"):
                    item[key] = _utc(item[key], key).isoformat().replace("+00:00", "Z")
                item["source_hashes"] = sorted(item["source_hashes"], key=lambda row: row["source_id"])
    data["decision_at_utc"] = decision.isoformat().replace("+00:00", "Z")
    data["entry_earliest_at_utc"] = entry.isoformat().replace("+00:00", "Z")
    data["exit_scheduled_at_utc"] = exit_at.isoformat().replace("+00:00", "Z")
    data["data_watermark_at_utc"] = watermark.isoformat().replace("+00:00", "Z")
    data["no_trade_reasons"] = sorted(data["no_trade_reasons"])
    for source in data["sources"]:
        for key in ("published_at_utc", "received_at_utc", "available_at_utc"):
            source[key] = _utc(source[key], key).isoformat().replace("+00:00", "Z")
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def digest(value: dict) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def feature_schema_digest(feature_evidence: list[dict]) -> str:
    """Hash the declared model input schema independently of values and source clocks."""
    rows = [{"feature_id": row["feature_id"], "feature_version": row["feature_version"],
             "definition_sha256": row["definition_sha256"]} for row in feature_evidence]
    rows.sort(key=lambda row: row["feature_id"])
    encoded = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
