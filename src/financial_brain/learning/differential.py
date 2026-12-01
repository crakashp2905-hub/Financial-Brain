"""Transition-level comparison of learner observations and canonical paper books."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from financial_brain.learning.pomdp import TradingObservation


class DifferentialValidationError(ValueError):
    """Learner state differs from the canonical OMS/ledger portfolio snapshot."""


@dataclass(frozen=True, slots=True)
class DifferentialCheckpoint:
    checkpoint_id: str
    observation: TradingObservation
    canonical_accounting: dict[str, Any]


@dataclass(frozen=True, slots=True)
class DifferentialReport:
    checkpoint_count: int
    observation_ids: tuple[str, ...]
    verified: bool
    sha256: str


def _money(value: object, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DifferentialValidationError(f"{field} must be a decimal amount") from exc
    if not result.is_finite():
        raise DifferentialValidationError(f"{field} must be finite")
    return result


def verify_portfolio_transition_series(checkpoints: Iterable[DifferentialCheckpoint]) -> DifferentialReport:
    """Compare every learner snapshot with a canonical OMS/ledger rebuild snapshot.

    A checkpoint must be supplied after each portfolio transition. This verifier
    checks the supplied sequence; it does not synthesize missing transitions or
    claim runner integration.
    """
    rows = tuple(checkpoints)
    if not rows:
        raise DifferentialValidationError("at least one portfolio transition checkpoint is required")
    ids: list[str] = []
    previous_at = None
    for checkpoint in rows:
        if not isinstance(checkpoint, DifferentialCheckpoint) or not checkpoint.checkpoint_id.strip():
            raise DifferentialValidationError("checkpoints require typed records and non-empty IDs")
        observation = checkpoint.observation
        if previous_at is not None and observation.observed_at_utc <= previous_at:
            raise DifferentialValidationError("portfolio transition checkpoints must advance in event time")
        previous_at = observation.observed_at_utc
        accounting = checkpoint.canonical_accounting
        if (accounting.get("status") not in {"RECONCILED_GROSS", "RECONCILED_NET"}
                or accounting.get("cash_reconciled") is not True
                or accounting.get("ledger_balanced") is not True
                or accounting.get("errors") != []
                or accounting.get("unresolved_order_ids") != []):
            raise DifferentialValidationError(f"{checkpoint.checkpoint_id}: canonical books are not reconciled")
        canonical_cash = _money(accounting.get("cash_inr"), "canonical cash")
        canonical_positions = accounting.get("positions")
        if not isinstance(canonical_positions, dict):
            raise DifferentialValidationError("canonical positions must be an object")
        parsed_positions = {str(key): _money(value, f"canonical position {key}")
                            for key, value in canonical_positions.items()}
        learner_positions = {str(key): _money(value, f"learner position {key}")
                             for key, value in observation.holdings.items() if _money(value, f"learner position {key}") != 0}
        if canonical_cash != observation.cash_inr:
            raise DifferentialValidationError(
                f"{checkpoint.checkpoint_id}: learner cash {observation.cash_inr} != OMS/ledger cash {canonical_cash}")
        if learner_positions != parsed_positions:
            raise DifferentialValidationError(
                f"{checkpoint.checkpoint_id}: learner positions differ from canonical OMS/ledger positions")
        ids.append(observation.observation_id)
    payload = {"checkpoint_ids": [row.checkpoint_id for row in rows], "observation_ids": ids,
               "timestamps": [row.observation.observed_at_utc.isoformat() for row in rows],
               "canonical_ledger_hashes": [row.canonical_accounting.get("ledger_sha256") for row in rows]}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return DifferentialReport(len(rows), tuple(ids), True, digest)
