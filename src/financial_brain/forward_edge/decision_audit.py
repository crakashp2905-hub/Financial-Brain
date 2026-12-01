"""Point-in-time replay audit for reconstructing a frozen candidate recommendation."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone


class DecisionAuditError(ValueError):
    """Decision replay cannot be compared using the declared frozen evidence."""


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise DecisionAuditError("decision evidence must be finite deterministic JSON") from error


def _sha256(value: object, field: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise DecisionAuditError(f"{field} must be lowercase SHA-256")
    return value


def _utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise DecisionAuditError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class AsOfDecisionInput:
    input_id: str
    source_id: str
    available_at_utc: datetime
    payload: Mapping[str, object]

    def body(self) -> dict[str, object]:
        if not self.input_id.strip() or not self.source_id.strip():
            raise DecisionAuditError("input and source IDs are required")
        available = _utc(self.available_at_utc, "input availability")
        payload = dict(self.payload)
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        return {"input_id": self.input_id, "source_id": self.source_id,
                "available_at_utc": available.isoformat(), "payload": payload,
                "payload_sha256": digest}


def input_manifest_sha256(inputs: Sequence[AsOfDecisionInput], *, decision_at_utc: datetime) -> str:
    decision = _utc(decision_at_utc, "decision time")
    if not inputs:
        raise DecisionAuditError("at least one point-in-time input is required")
    rows = [row.body() for row in inputs]
    ids = [str(row["input_id"]) for row in rows]
    if len(ids) != len(set(ids)):
        raise DecisionAuditError("decision input IDs must be unique")
    future = [row["input_id"] for row in rows
              if datetime.fromisoformat(str(row["available_at_utc"])) > decision]
    if future:
        raise DecisionAuditError(f"inputs unavailable at decision time are prohibited: {sorted(map(str, future))}")
    return hashlib.sha256(_canonical(sorted(rows, key=lambda row: str(row["input_id"])))).hexdigest()


@dataclass(frozen=True, slots=True)
class FrozenDecisionReceipt:
    decision_id: str
    candidate_id: str
    decision_at_utc: datetime
    strategy_sha256: str
    model_sha256: str
    parameters_sha256: str
    risk_policy_sha256: str
    input_manifest_sha256: str
    action: str
    reason_codes: tuple[str, ...]
    requested_notional_inr: float
    output_sha256: str
    receipt_sha256: str

    @classmethod
    def create(cls, *, decision_id: str, candidate_id: str, decision_at_utc: datetime,
               strategy_sha256: str, model_sha256: str, parameters_sha256: str,
               risk_policy_sha256: str, input_manifest: str,
               result: Mapping[str, object]) -> FrozenDecisionReceipt:
        action = result.get("action")
        reasons = result.get("reason_codes")
        notional = result.get("requested_notional_inr")
        if (not isinstance(action, str) or not action.strip()
                or not isinstance(reasons, (list, tuple))
                or any(not isinstance(code, str) or not code.strip() for code in reasons)
                or isinstance(notional, bool) or not isinstance(notional, (int, float))
                or not math.isfinite(notional) or notional < 0):
            raise DecisionAuditError("frozen decision result needs action, reason codes and valid notional")
        output_hash = hashlib.sha256(_canonical(dict(result))).hexdigest()
        reason_codes = sorted(set(str(code) for code in reasons))
        body = {
            "decision_id": decision_id, "candidate_id": candidate_id,
            "decision_at_utc": _utc(decision_at_utc, "decision time").isoformat(),
            "strategy_sha256": strategy_sha256, "model_sha256": model_sha256,
            "parameters_sha256": parameters_sha256, "risk_policy_sha256": risk_policy_sha256,
            "input_manifest_sha256": input_manifest, "action": action,
            "reason_codes": reason_codes, "requested_notional_inr": float(notional),
            "output_sha256": output_hash,
        }
        for field in ("strategy_sha256", "model_sha256", "parameters_sha256",
                      "risk_policy_sha256", "input_manifest_sha256"):
            _sha256(body[field], field)
        if not decision_id.strip() or not candidate_id.strip():
            raise DecisionAuditError("decision and candidate IDs are required")
        receipt_hash = hashlib.sha256(_canonical(body)).hexdigest()
        return cls(decision_id, candidate_id, _utc(decision_at_utc, "decision time"),
                   strategy_sha256, model_sha256, parameters_sha256, risk_policy_sha256,
                   input_manifest, action, tuple(reason_codes), float(notional),
                   output_hash, receipt_hash)

    def body(self) -> dict[str, object]:
        return {
            "decision_id": self.decision_id, "candidate_id": self.candidate_id,
            "decision_at_utc": _utc(self.decision_at_utc, "decision time").isoformat(),
            "strategy_sha256": self.strategy_sha256, "model_sha256": self.model_sha256,
            "parameters_sha256": self.parameters_sha256, "risk_policy_sha256": self.risk_policy_sha256,
            "input_manifest_sha256": self.input_manifest_sha256, "action": self.action,
            "reason_codes": list(self.reason_codes),
            "requested_notional_inr": self.requested_notional_inr,
            "output_sha256": self.output_sha256,
        }

    def verify(self) -> bool:
        return hashlib.sha256(_canonical(self.body())).hexdigest() == self.receipt_sha256


def audit_point_in_time_decision(*, receipt: FrozenDecisionReceipt,
                                 inputs: Sequence[AsOfDecisionInput],
                                 strategy_sha256: str, model_sha256: str,
                                 parameters_sha256: str, risk_policy_sha256: str,
                                 evaluate: Callable[[str, tuple[dict[str, object], ...], datetime],
                                                    Mapping[str, object]]) -> dict[str, object]:
    """Rerun a candidate only on inputs available at the frozen decision timestamp."""
    if not receipt.verify():
        raise DecisionAuditError("frozen decision receipt checksum is invalid")
    identity = {
        "strategy_sha256": strategy_sha256, "model_sha256": model_sha256,
        "parameters_sha256": parameters_sha256, "risk_policy_sha256": risk_policy_sha256,
    }
    for field, value in identity.items():
        _sha256(value, field)
    identity_matches = all(getattr(receipt, field) == value for field, value in identity.items())
    observed_manifest = input_manifest_sha256(inputs, decision_at_utc=receipt.decision_at_utc)
    manifest_matches = observed_manifest == receipt.input_manifest_sha256
    if not identity_matches or not manifest_matches:
        status = "FROZEN_INPUT_OR_POLICY_MISMATCH"
        replayed: Mapping[str, object] | None = None
    else:
        rows = tuple(sorted((row.body() for row in inputs), key=lambda row: str(row["input_id"])))
        replayed = evaluate(receipt.candidate_id, rows, _utc(receipt.decision_at_utc, "decision time"))
        status = "REPRODUCED" if hashlib.sha256(_canonical(dict(replayed))).hexdigest() == receipt.output_sha256 \
            else "DECISION_MISMATCH"
    body: dict[str, object] = {
        "schema": "fb.point-in-time-decision-audit.v1",
        "status": status,
        "decision_id": receipt.decision_id,
        "candidate_id": receipt.candidate_id,
        "decision_at_utc": _utc(receipt.decision_at_utc, "decision time").isoformat(),
        "recorded_decision": {
            "action": receipt.action, "reason_codes": list(receipt.reason_codes),
            "requested_notional_inr": receipt.requested_notional_inr,
            "output_sha256": receipt.output_sha256,
        },
        "replayed_decision": None if replayed is None else dict(replayed),
        "replay_output_sha256": (None if replayed is None
                                  else hashlib.sha256(_canonical(dict(replayed))).hexdigest()),
        "input_manifest_sha256": observed_manifest,
        "input_ids": sorted(row.input_id for row in inputs),
        "input_source_ids": sorted({row.source_id for row in inputs}),
        "input_available_at_utc": {row.input_id: _utc(row.available_at_utc, "input availability").isoformat()
                                    for row in sorted(inputs, key=lambda value: value.input_id)},
        "strategy_sha256": strategy_sha256, "model_sha256": model_sha256,
        "parameters_sha256": parameters_sha256, "risk_policy_sha256": risk_policy_sha256,
        "receipt_sha256": receipt.receipt_sha256,
        "independent_custody_verified": False,
        "profitability_claim": False,
    }
    body["report_sha256"] = hashlib.sha256(_canonical(body)).hexdigest()
    return body
