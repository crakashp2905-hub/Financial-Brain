"""Machine-checkable preregistration and protected-candidate evaluation boundary."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping, Protocol

from financial_brain.research.strategy_grammar import StrategyGrammar
from financial_brain.research.strategy_interpreter import Evaluation, EvaluationContext, FeaturePoint


class StrategyPreregistrationError(PermissionError):
    """Protected candidate does not match its prior immutable DSL preregistration."""


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise StrategyPreregistrationError(f"{field} must be a lowercase SHA-256")


def _aware(value: datetime, field: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise StrategyPreregistrationError(f"{field} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ProtectedBacktestSpec:
    semantic_trial_sha256: str
    grammar_sha256: str
    dataset_manifest_sha256: str
    data_split_manifest_sha256: str
    execution_model_sha256: str
    evaluation_protocol_sha256: str
    environment_sha256: str
    cost_schedule_bundle_sha256: str
    window_start: datetime
    window_end: datetime
    random_seed: int
    required_metrics: tuple[str, ...]

    def __post_init__(self) -> None:
        for value, field in (
            (self.semantic_trial_sha256, "semantic trial identity"),
            (self.grammar_sha256, "grammar hash"),
            (self.dataset_manifest_sha256, "dataset manifest hash"),
            (self.data_split_manifest_sha256, "data split manifest hash"),
            (self.execution_model_sha256, "execution model hash"),
            (self.evaluation_protocol_sha256, "evaluation protocol hash"),
            (self.environment_sha256, "environment hash"),
            (self.cost_schedule_bundle_sha256, "cost schedule bundle hash"),
        ):
            _sha(value, field)
        _aware(self.window_start, "backtest window start")
        _aware(self.window_end, "backtest window end")
        if self.window_end < self.window_start:
            raise StrategyPreregistrationError("backtest window end precedes its start")
        if type(self.random_seed) is not int or self.random_seed < 0:
            raise StrategyPreregistrationError("backtest random seed must be a non-negative integer")
        if (not isinstance(self.required_metrics, tuple) or not self.required_metrics
                or any(not isinstance(value, str) or not value.strip() for value in self.required_metrics)
                or len(set(self.required_metrics)) != len(self.required_metrics)):
            raise StrategyPreregistrationError("preregistered required metrics must be unique non-empty names")

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.protected_strategy_backtest_spec.v1",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "grammar_sha256": self.grammar_sha256,
            "dataset_manifest_sha256": self.dataset_manifest_sha256,
            "data_split_manifest_sha256": self.data_split_manifest_sha256,
            "execution_model_sha256": self.execution_model_sha256,
            "evaluation_protocol_sha256": self.evaluation_protocol_sha256,
            "environment_sha256": self.environment_sha256,
            "cost_schedule_bundle_sha256": self.cost_schedule_bundle_sha256,
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "random_seed": self.random_seed,
            "required_metrics": list(self.required_metrics),
        }

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.body(), sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ProtectedBacktestPermit:
    semantic_trial_sha256: str
    registration_event_sha256: str
    backtest_spec_sha256: str
    authorization_event_sha256: str
    authorized_at: datetime


class ProtectedLedger(Protocol):
    def verify_protected_backtest_permit(
        self,
        permit: ProtectedBacktestPermit,
        grammar: StrategyGrammar,
        *,
        dataset_manifest_sha256: str,
        evaluation_protocol_sha256: str,
        decision_at: datetime,
    ) -> bool: ...


def evaluate_protected_strategy(
    ledger: ProtectedLedger,
    permit: ProtectedBacktestPermit,
    grammar: StrategyGrammar,
    inputs: Mapping[str, tuple[FeaturePoint, ...]],
    decision_at: datetime,
    *,
    dataset_manifest_sha256: str,
    evaluation_protocol_sha256: str,
    context: EvaluationContext | None = None,
) -> Evaluation:
    """Evaluate one protected as-of decision only after verifying its durable permit."""
    if not ledger.verify_protected_backtest_permit(
        permit, grammar, dataset_manifest_sha256=dataset_manifest_sha256,
        evaluation_protocol_sha256=evaluation_protocol_sha256, decision_at=decision_at,
    ):
        raise StrategyPreregistrationError("protected candidate is not covered by a valid preregistration permit")
    from financial_brain.research.strategy_interpreter import evaluate_strategy

    return evaluate_strategy(grammar, inputs, decision_at, context)


__all__ = [
    "ProtectedBacktestPermit", "ProtectedBacktestSpec", "ProtectedLedger",
    "StrategyPreregistrationError", "evaluate_protected_strategy",
]
