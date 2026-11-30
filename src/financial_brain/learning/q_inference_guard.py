"""Fail-closed guards for offline Q inference outside observed state/action support."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Mapping

from .action_support import ActionSupportResult

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class QInferenceGuardError(ValueError):
    """Malformed Q evidence or domain-safety context."""


@dataclass(frozen=True, slots=True)
class QInferenceGuardConfig:
    training_manifest_sha256: str
    observed_option_contract_ids: frozenset[str]
    observed_quote_regimes: frozenset[str]
    maximum_training_leverage: float
    absolute_maximum_leverage: float
    safe_fallback_action: str = "CASH"
    maximum_q_uncertainty: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.training_manifest_sha256, str) or _SHA256.fullmatch(
            self.training_manifest_sha256
        ) is None:
            raise QInferenceGuardError("frozen training manifest SHA-256 is required")
        for name, values in (("option contracts", self.observed_option_contract_ids),
                             ("quote regimes", self.observed_quote_regimes)):
            if not isinstance(values, frozenset) or any(
                not isinstance(value, str) or not value.strip() for value in values
            ):
                raise QInferenceGuardError(f"observed {name} must be a frozen set of identities")
        for name in ("maximum_training_leverage", "absolute_maximum_leverage"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise QInferenceGuardError(f"{name} must be finite and positive")
        if self.maximum_training_leverage > self.absolute_maximum_leverage:
            raise QInferenceGuardError("training leverage cannot exceed the absolute inference cap")
        if not isinstance(self.safe_fallback_action, str) or not self.safe_fallback_action.strip():
            raise QInferenceGuardError("safe fallback action is required")
        if (isinstance(self.maximum_q_uncertainty, bool)
                or not isinstance(self.maximum_q_uncertainty, (int, float))
                or not math.isfinite(self.maximum_q_uncertainty) or self.maximum_q_uncertainty < 0):
            raise QInferenceGuardError("maximum Q uncertainty must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class QInferenceRequest:
    instrument_type: str
    contract_id: str | None
    leverage: float
    quote_regime: str
    feasible_actions: tuple[str, ...]
    action_support: tuple[ActionSupportResult, ...]
    q_values: Mapping[str, float]
    q_uncertainty: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class QInferenceDecision:
    authorized: bool
    selected_action: str
    reason_codes: tuple[str, ...]
    supported_actions: tuple[str, ...]
    q_value: float | None
    training_manifest_sha256: str
    receipt_sha256: str


def guard_offline_q_inference(
    request: QInferenceRequest, *, config: QInferenceGuardConfig,
) -> QInferenceDecision:
    """Select only when contract, leverage, regime, and every Q action are supported.

    Any missing or out-of-distribution domain/action input returns the configured
    safe fallback, never a guessed Q value. The decision is research inference only;
    it does not authorize orders or live financial execution.
    """
    if not isinstance(config, QInferenceGuardConfig) or not isinstance(request, QInferenceRequest):
        raise QInferenceGuardError("typed frozen Q request and guard config are required")
    if request.instrument_type not in {"CASH_EQUITY", "OPTIONS"}:
        raise QInferenceGuardError("instrument type must be CASH_EQUITY or OPTIONS")
    reasons: list[str] = []
    if (isinstance(request.leverage, bool) or not isinstance(request.leverage, (int, float))
            or not math.isfinite(request.leverage) or request.leverage < 0):
        reasons.append("INVALID_LEVERAGE")
    elif request.leverage > min(config.maximum_training_leverage,
                                config.absolute_maximum_leverage):
        reasons.append("LEVERAGE_OUTSIDE_TRAINING_SUPPORT")
    if not isinstance(request.quote_regime, str) or request.quote_regime not in config.observed_quote_regimes:
        reasons.append("UNOBSERVED_QUOTE_REGIME")
    if request.instrument_type == "OPTIONS":
        if (not isinstance(request.contract_id, str)
                or request.contract_id not in config.observed_option_contract_ids):
            reasons.append("UNSEEN_OPTION_CONTRACT")
    if (not isinstance(request.feasible_actions, tuple) or not request.feasible_actions
            or any(not isinstance(action, str) or not action.strip()
                   for action in request.feasible_actions)
            or len(set(request.feasible_actions)) != len(request.feasible_actions)):
        raise QInferenceGuardError("unique decision-time feasible actions are required")
    if config.safe_fallback_action not in request.feasible_actions:
        raise QInferenceGuardError("safe fallback action must remain in feasible support")
    if not isinstance(request.q_uncertainty, Mapping) or not request.q_uncertainty:
        reasons.append("Q_UNCERTAINTY_MISSING")
    elif (not isinstance(request.q_values, Mapping)
          or set(request.q_uncertainty) != set(request.q_values)):
        reasons.append("Q_UNCERTAINTY_SUPPORT_MISMATCH")
    else:
        for action, uncertainty in request.q_uncertainty.items():
            if (not isinstance(action, str) or action not in request.feasible_actions
                    or isinstance(uncertainty, bool)
                    or not isinstance(uncertainty, (int, float))
                    or not math.isfinite(uncertainty) or uncertainty < 0):
                reasons.append("INVALID_Q_UNCERTAINTY")
                break
            if uncertainty > config.maximum_q_uncertainty:
                reasons.append("Q_UNCERTAINTY_ABOVE_LIMIT")
                break
    if not isinstance(request.q_values, Mapping) or not request.q_values:
        reasons.append("Q_VALUES_MISSING")
    else:
        for action, q_input in request.q_values.items():
            if (not isinstance(action, str) or action not in request.feasible_actions
                    or isinstance(q_input, bool) or not isinstance(q_input, (int, float))
                    or not math.isfinite(q_input)):
                reasons.append("INVALID_OR_INFEASIBLE_Q_ACTION")
                break
    if not isinstance(request.action_support, tuple) or any(
        not isinstance(result, ActionSupportResult) for result in request.action_support
    ):
        reasons.append("ACTION_SUPPORT_EVIDENCE_MISSING")
    support_rows = (request.action_support if isinstance(request.action_support, tuple)
                    and all(isinstance(result, ActionSupportResult)
                            for result in request.action_support) else ())
    support_by_action = {result.action: result for result in support_rows}
    if len(support_by_action) != len(support_rows):
        reasons.append("DUPLICATE_ACTION_SUPPORT_EVIDENCE")
    if isinstance(request.q_values, Mapping):
        for action in request.q_values:
            result = support_by_action.get(action)
            if result is None or not result.in_distribution:
                reasons.append("Q_ACTION_OUTSIDE_LOGGED_STATE_ACTION_SUPPORT")
                break
    reasons = sorted(set(reasons))
    authorized = not reasons
    selected = config.safe_fallback_action
    value: float | None = None
    if authorized:
        selected = max(request.q_values, key=lambda action: (request.q_values[action], action))
        value = float(request.q_values[selected])
    body = {
        "schema": "fb.learning.q_inference_guard.v1",
        "training_manifest_sha256": config.training_manifest_sha256,
        "instrument_type": request.instrument_type, "contract_id": request.contract_id,
        "leverage": request.leverage, "quote_regime": request.quote_regime,
        "feasible_actions": request.feasible_actions,
        "q_uncertainty": {str(key): (float(value) if isinstance(value, (int, float))
                                       and not isinstance(value, bool) and math.isfinite(value)
                                       else repr(value))
                          for key, value in request.q_uncertainty.items()}
                         if isinstance(request.q_uncertainty, Mapping) else {},
        "q_values": {str(key): (float(value) if isinstance(value, (int, float))
                                  and not isinstance(value, bool) and math.isfinite(value)
                                  else repr(value))
                      for key, value in request.q_values.items()}
                     if isinstance(request.q_values, Mapping) else {},
        "authorized": authorized,
        "selected_action": selected, "reason_codes": reasons,
        "support_receipts": {key: value.receipt_sha256 for key, value in sorted(support_by_action.items())},
    }
    digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return QInferenceDecision(authorized, selected, tuple(reasons),
                              tuple(sorted(support_by_action)), value,
                              config.training_manifest_sha256, digest)


__all__ = ["QInferenceDecision", "QInferenceGuardConfig", "QInferenceGuardError",
           "QInferenceRequest", "guard_offline_q_inference"]
