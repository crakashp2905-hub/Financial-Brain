"""Join option subledger lifecycle, canonical position P&L and Greek evidence."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


class OptionsLifecycleLearningError(ValueError):
    """Option lifecycle and canonical learner evidence do not reconcile."""


def _decimal(value: object, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise OptionsLifecycleLearningError(f"{field} must be decimal") from exc
    if not result.is_finite():
        raise OptionsLifecycleLearningError(f"{field} must be finite")
    return result


def _utc(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OptionsLifecycleLearningError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha(value: object, field: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise OptionsLifecycleLearningError(f"{field} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class OptionPackageLearningState:
    package_id: str
    lifecycle_status: str
    defined_risk: bool
    position_gross_pnl_inr: Decimal
    premium_cash_flow_inr: Decimal
    theta_attribution_inr: Decimal
    iv_attribution_inr: Decimal
    attribution_residual_inr: Decimal
    package_event_chain_sha256: str
    ledger_event_count: int
    greek_report_sha256: tuple[str, ...]
    mark_source: str
    learning_eligible: bool
    broker_settlement_observed: bool
    state_sha256: str


def assess_option_package_for_learning(*, package: Mapping[str, Any],
                                      canonical_snapshot: Mapping[str, Any],
                                      canonical_event_count: int,
                                      expected_contract_ids: tuple[str, ...],
                                      as_of: datetime,
                                      greek_bridges_by_contract: Mapping[str, Mapping[str, Any]] | None = None,
                                      max_mark_age: timedelta = timedelta(seconds=90)
                                      ) -> OptionPackageLearningState:
    """Validate open or settled option state before exposing it to a learner.

    The derivatives subledger is authoritative for premium and lifecycle state;
    canonical ledger positions are authoritative for marked/realized P&L. Open
    packages must be balanced and defined-risk, all legs marked at point in time,
    and each leg must have a reconciled Greek bridge. Expired packages require
    settlement evidence for every expected contract and zero open option units.
    Output P&L is explicitly gross: posted transaction costs must be joined once
    through the separate canonical cost attribution contract.
    """
    if not isinstance(package, Mapping) or not isinstance(canonical_snapshot, Mapping):
        raise OptionsLifecycleLearningError("subledger package and canonical ledger snapshots are required")
    as_of_utc = _utc(as_of, "learning as-of time")
    if not isinstance(max_mark_age, timedelta) or max_mark_age < timedelta(0):
        raise OptionsLifecycleLearningError("maximum mark age must be non-negative")
    package_id = package.get("package_id")
    if not isinstance(package_id, str) or not package_id.strip():
        raise OptionsLifecycleLearningError("option package ID is required")
    event_chain_hash = _sha(package.get("event_chain_sha256"), "derivatives event-chain hash")
    event_count = package.get("event_count")
    if type(event_count) is not int or event_count <= 0:
        raise OptionsLifecycleLearningError("option package must contain lifecycle events")
    if (not isinstance(expected_contract_ids, tuple) or not expected_contract_ids
            or any(not isinstance(value, str) or not value.strip() for value in expected_contract_ids)
            or len(set(expected_contract_ids)) != len(expected_contract_ids)):
        raise OptionsLifecycleLearningError("expected option contract IDs must be explicit and unique")
    if package.get("structure") not in {"DEBIT_VERTICAL", "UNDEFINED_RISK"}:
        raise OptionsLifecycleLearningError("option package structure is not recognized")
    status = package.get("status")
    if status in {"UNFILLED", "UNHEDGED_PARTIAL", "OPEN_UNDEFINED_RISK", "PARTIALLY_SETTLED"}:
        raise OptionsLifecycleLearningError(f"option package lifecycle is not learner-eligible: {status}")
    if canonical_snapshot.get("projection_complete") is not True:
        raise OptionsLifecycleLearningError("canonical option ledger projection is incomplete")
    if canonical_snapshot.get("unresolved_positions") != []:
        raise OptionsLifecycleLearningError("canonical account contains unresolved positions")
    ledger_count = canonical_event_count
    if type(ledger_count) is not int or ledger_count <= 0:
        raise OptionsLifecycleLearningError("canonical ledger event count is required")
    rows = canonical_snapshot.get("positions")
    if not isinstance(rows, list):
        raise OptionsLifecycleLearningError("canonical ledger positions are missing")
    option_rows = [row for row in rows if isinstance(row, Mapping)
                   and row.get("sleeve_id") == package_id and row.get("asset_class") == "OPTION"]
    by_contract: dict[str, Mapping[str, Any]] = {}
    for row in option_rows:
        instrument = row.get("instrument_id")
        if not isinstance(instrument, str) or instrument in by_contract:
            raise OptionsLifecycleLearningError("canonical option contract rows must be unique and identified")
        by_contract[instrument] = row
    if set(by_contract) != set(expected_contract_ids):
        raise OptionsLifecycleLearningError("canonical option rows must match every package contract")

    leg_contracts = package.get("leg_contract_ids")
    leg_fills = package.get("leg_filled_quantities")
    leg_requests = package.get("leg_requested_quantities")
    leg_sides = package.get("leg_sides")
    if not isinstance(leg_contracts, Mapping):
        raise OptionsLifecycleLearningError("verified subledger contract identities are missing")
    if not isinstance(leg_fills, Mapping):
        raise OptionsLifecycleLearningError("verified subledger fill identities are missing")
    if not isinstance(leg_requests, Mapping):
        raise OptionsLifecycleLearningError("verified subledger requested quantities are missing")
    if not isinstance(leg_sides, Mapping):
        raise OptionsLifecycleLearningError("verified subledger side identities are missing")
    if any(not isinstance(key, str) for key in leg_contracts):
        raise OptionsLifecycleLearningError("verified subledger leg IDs must be strings")
    if any(not isinstance(value, str) for value in leg_contracts.values()):
        raise OptionsLifecycleLearningError("verified subledger contract IDs must be strings")
    if any(not isinstance(key, str) for mapping in (leg_fills, leg_requests, leg_sides) for key in mapping):
        raise OptionsLifecycleLearningError("verified subledger leg IDs must be strings")
    if any(not isinstance(value, str) for value in leg_sides.values()):
        raise OptionsLifecycleLearningError("verified subledger sides must be strings")
    if set(leg_contracts.values()) != set(expected_contract_ids):
        raise OptionsLifecycleLearningError("expected contracts must match subledger package definitions")
    if not (set(leg_contracts) == set(leg_fills) == set(leg_requests) == set(leg_sides)):
        raise OptionsLifecycleLearningError("subledger leg definition and fill identities differ")
    contract_to_leg = {contract: leg_id for leg_id, contract in leg_contracts.items()}
    for contract_id, row in by_contract.items():
        leg_id = contract_to_leg[contract_id]
        filled = leg_fills[leg_id]
        requested = leg_requests[leg_id]
        side = leg_sides[leg_id]
        if type(filled) is not int or type(requested) is not int or not 0 <= filled <= requested:
            raise OptionsLifecycleLearningError(f"{contract_id}: invalid subledger filled/requested quantity")
        if side not in {"BUY", "SELL"}:
            raise OptionsLifecycleLearningError(f"{contract_id}: invalid subledger option side")
        expected_signed = Decimal(filled) * (Decimal(1) if side == "BUY" else Decimal(-1))
        if status == "SETTLED":
            if _decimal(row.get("quantity"), "settled canonical option quantity") != 0:
                raise OptionsLifecycleLearningError("settled option contracts must have zero canonical quantity")
        elif _decimal(row.get("quantity"), "canonical option quantity") != expected_signed:
            raise OptionsLifecycleLearningError(
                f"{contract_id}: canonical option quantity differs from verified subledger fills"
            )

    settlement_status = package.get("settlement_status")
    settled = settlement_status == "SETTLED"
    defined_risk = package.get("structure") == "DEBIT_VERTICAL"
    if settled:
        if status != "SETTLED":
            raise OptionsLifecycleLearningError("package and settlement lifecycle statuses conflict")
        settlements = package.get("settlements")
        if not isinstance(settlements, list):
            raise OptionsLifecycleLearningError("settled option package requires expiry evidence rows")
        settled_ids = {row.get("contract_id") for row in settlements if isinstance(row, Mapping)}
        if not set(expected_contract_ids) <= settled_ids:
            raise OptionsLifecycleLearningError("expiry settlement evidence must cover every option contract")
        lifecycle = "SETTLED"
        mark_source = "CANONICAL_EXPIRY_SETTLEMENT"
    else:
        if settlement_status != "NOT_SETTLED":
            raise OptionsLifecycleLearningError("option settlement state must be explicitly settled or not settled")
        if status not in {"OPEN_DEFINED_RISK", "BALANCED_PARTIAL"}:
            raise OptionsLifecycleLearningError("open option package lifecycle status is not eligible")
        if package.get("structure") != "DEBIT_VERTICAL" or package.get("defined_risk") is not True:
            raise OptionsLifecycleLearningError("open learner option exposure must be a defined-risk debit spread")
        if _decimal(package.get("premium_cash_flow_inr"), "option premium cash flow") >= 0:
            raise OptionsLifecycleLearningError("open debit spread must have net premium paid")
        quantities = []
        for contract_id, row in by_contract.items():
            quantity = _decimal(row.get("quantity"), f"{contract_id} quantity")
            if quantity == 0:
                raise OptionsLifecycleLearningError("open spread cannot have a missing/closed canonical leg")
            quantities.append(abs(quantity))
            mark = row.get("mark")
            mark_at = row.get("mark_at")
            if mark is None or not isinstance(mark_at, str):
                raise OptionsLifecycleLearningError(f"{contract_id}: option mark and timestamp are required")
            try:
                mark_time = _utc(datetime.fromisoformat(mark_at.replace("Z", "+00:00")), "option mark time")
            except ValueError as exc:
                raise OptionsLifecycleLearningError(f"{contract_id}: option mark timestamp is invalid") from exc
            if mark_time > as_of_utc or as_of_utc - mark_time > max_mark_age:
                raise OptionsLifecycleLearningError(f"{contract_id}: option mark is future-dated or stale")
            _decimal(mark, f"{contract_id} option mark")
        if len(set(quantities)) != 1:
            raise OptionsLifecycleLearningError("canonical spread legs must have balanced open quantities")
        lifecycle = "OPEN_DEFINED_RISK"
        mark_source = "CANONICAL_POINT_IN_TIME_OPTION_MARKS"

    greek_bridges = greek_bridges_by_contract or {}
    greek_hashes: list[str] = []
    theta = Decimal(0)
    iv = Decimal(0)
    residual = Decimal(0)
    if not settled:
        if set(greek_bridges) != set(expected_contract_ids):
            raise OptionsLifecycleLearningError("each open option leg needs one reconciled theta/IV bridge")
        for contract_id in expected_contract_ids:
            bridge = greek_bridges[contract_id]
            if not isinstance(bridge, Mapping) or bridge.get("reconciled") is not True:
                raise OptionsLifecycleLearningError(f"{contract_id}: Greek attribution bridge did not reconcile")
            greek_hashes.append(_sha(bridge.get("report_sha256"), f"{contract_id} Greek report hash"))
            theta += _decimal(bridge.get("theta_decay_inr"), f"{contract_id} theta attribution")
            iv += _decimal(bridge.get("implied_volatility_change_inr"), f"{contract_id} IV attribution")
            residual += _decimal(bridge.get("model_residual_inr"), f"{contract_id} model residual")

    gross_pnl = Decimal(0)
    for row in option_rows:
        realized = _decimal(row.get("realized_pnl"), "canonical realized option P&L")
        unrealized_raw = row.get("unrealized_pnl")
        if unrealized_raw is None:
            if _decimal(row.get("quantity"), "canonical option quantity") != 0 or not settled:
                raise OptionsLifecycleLearningError(
                    "open canonical option P&L is missing a realized/unrealized component"
                )
            unrealized = Decimal(0)
        else:
            unrealized = _decimal(unrealized_raw, "canonical unrealized option P&L")
        gross_pnl += realized + unrealized
    body = {
        "schema": "fb.learning.option_package_state.v1",
        "package_id": package_id, "lifecycle_status": lifecycle,
        "defined_risk": defined_risk, "position_gross_pnl_inr": str(gross_pnl),
        "premium_cash_flow_inr": str(_decimal(package.get("premium_cash_flow_inr"), "option premium cash flow")),
        "theta_attribution_inr": str(theta), "iv_attribution_inr": str(iv),
        "attribution_residual_inr": str(residual),
        "package_event_chain_sha256": event_chain_hash,
        "ledger_event_count": ledger_count, "greek_report_sha256": sorted(greek_hashes),
        "mark_source": mark_source, "pnl_basis": "GROSS_CANONICAL_POSITION_PNL_COSTS_NOT_INCLUDED",
        "broker_settlement_observed": False,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return OptionPackageLearningState(
        package_id, lifecycle, defined_risk, gross_pnl,
        _decimal(package.get("premium_cash_flow_inr"), "option premium cash flow"),
        theta, iv, residual, event_chain_hash, ledger_count, tuple(sorted(greek_hashes)),
        mark_source, True, False, digest,
    )
