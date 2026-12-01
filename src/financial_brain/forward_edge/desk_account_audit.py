"""Deterministic per-desk paper account audit from frozen source records.

This report validates caller-supplied canonical snapshots; it does not fetch or
authenticate broker, settlement, order, or market data.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from ..portfolio.canonical_ledger import CanonicalPortfolioLedger


class DeskAccountAuditError(ValueError):
    """A desk snapshot is incomplete, inconsistent, or invalid."""


_SHA = re.compile(r"^[0-9a-f]{64}$")


def _amount(value: Decimal | int | str, label: str) -> Decimal:
    if isinstance(value, bool):
        raise DeskAccountAuditError(f"{label} must be a finite decimal")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise DeskAccountAuditError(f"{label} must be a finite decimal") from exc
    if not result.is_finite():
        raise DeskAccountAuditError(f"{label} must be a finite decimal")
    return result


def _hash(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise DeskAccountAuditError(f"{label} must be lowercase SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class DeskPosition:
    position_id: str
    instrument_id: str
    asset_class: str
    quantity: Decimal | int | str
    mark_inr: Decimal | int | str
    multiplier: Decimal | int | str
    exposure_inr: Decimal | int | str
    nav_contribution_inr: Decimal | int | str
    valuation_basis: str
    source_ref: str
    source_sha256: str

    def normalized(self) -> dict[str, str]:
        if not all(isinstance(v, str) and v.strip() for v in
                   (self.position_id, self.instrument_id, self.asset_class, self.source_ref)):
            raise DeskAccountAuditError("position identity, asset class and source reference are required")
        quantity = _amount(self.quantity, "position quantity")
        mark = _amount(self.mark_inr, "position mark")
        multiplier = _amount(self.multiplier, "position multiplier")
        exposure = _amount(self.exposure_inr, "position exposure")
        nav_contribution = _amount(self.nav_contribution_inr, "position NAV contribution")
        if quantity == 0 or mark < 0 or multiplier <= 0 or exposure != quantity * mark * multiplier:
            raise DeskAccountAuditError("position exposure must equal signed quantity times mark and multiplier")
        if self.valuation_basis not in {"CASH_ASSET_MARK_TO_MARKET", "FUTURES_VARIATION_MARGIN"}:
            raise DeskAccountAuditError("unsupported position valuation basis")
        if self.asset_class.strip().upper() == "FUTURE":
            if self.valuation_basis != "FUTURES_VARIATION_MARGIN":
                raise DeskAccountAuditError("futures NAV contribution must use variation-margin accounting")
        elif self.valuation_basis != "CASH_ASSET_MARK_TO_MARKET" or nav_contribution != exposure:
            raise DeskAccountAuditError("cash-asset NAV contribution must equal marked market value")
        return {"position_id": self.position_id.strip(), "instrument_id": self.instrument_id.strip(),
                "asset_class": self.asset_class.strip().upper(), "quantity": str(quantity),
                "mark_inr": str(mark), "multiplier": str(multiplier),
                "exposure_inr": str(exposure), "nav_contribution_inr": str(nav_contribution),
                "valuation_basis": self.valuation_basis,
                "source_ref": self.source_ref.strip(),
                "source_sha256": _hash(self.source_sha256, "position source hash")}


@dataclass(frozen=True, slots=True)
class PendingInstruction:
    instruction_id: str
    status: str
    source_ref: str
    source_sha256: str

    def normalized(self) -> dict[str, str]:
        if not all(isinstance(v, str) and v.strip() for v in
                   (self.instruction_id, self.status, self.source_ref)):
            raise DeskAccountAuditError("pending instruction identity, status and source are required")
        return {"instruction_id": self.instruction_id.strip(), "status": self.status.strip().upper(),
                "source_ref": self.source_ref.strip(),
                "source_sha256": _hash(self.source_sha256, "instruction source hash")}


@dataclass(frozen=True, slots=True)
class UnresolvedDeskPosition:
    unresolved_id: str
    instrument_id: str
    asset_class: str
    reported_quantity: Decimal | int | str
    source_ref: str
    source_sha256: str

    def normalized(self) -> dict[str, str]:
        if not all(isinstance(value, str) and value.strip() for value in
                   (self.unresolved_id, self.instrument_id, self.asset_class, self.source_ref)):
            raise DeskAccountAuditError("unresolved position identity and source are required")
        quantity = _amount(self.reported_quantity, "unresolved quantity")
        if quantity == 0:
            raise DeskAccountAuditError("unresolved quantity cannot be zero")
        return {"unresolved_id": self.unresolved_id.strip(), "instrument_id": self.instrument_id.strip(),
                "asset_class": self.asset_class.strip().upper(), "reported_quantity": str(quantity),
                "source_ref": self.source_ref.strip(),
                "source_sha256": _hash(self.source_sha256, "unresolved position source hash")}


@dataclass(frozen=True, slots=True)
class DeskAccountSnapshot:
    desk_id: str
    account_id: str
    as_of: str
    period_start: str
    currency: str
    cash: Decimal | int | str
    nav: Decimal | int | str
    opening_nav: Decimal | int | str
    external_flows: Decimal | int | str
    cash_receivables: Decimal | int | str
    settled_units: tuple[tuple[str, Decimal | int | str], ...] | None
    positions: tuple[DeskPosition, ...]
    pending_instructions: tuple[PendingInstruction, ...] | None
    unresolved_positions: tuple[UnresolvedDeskPosition, ...] | None
    source_ref: str
    source_sha256: str


def build_desk_account_audit(*, report_id: str, snapshots: tuple[DeskAccountSnapshot, ...],
                              tolerance_inr: Decimal | int | str = "0.02") -> dict[str, object]:
    """Validate and hash one point-in-time audit row per isolated paper desk.

    A missing pending-instruction feed or non-INR unit valuation is reported as a
    completeness gap. It is never silently interpreted as an empty queue or zero units.
    """
    if not isinstance(report_id, str) or not report_id.strip() or not snapshots:
        raise DeskAccountAuditError("report ID and at least one desk snapshot are required")
    tolerance = _amount(tolerance_inr, "tolerance")
    if tolerance < 0:
        raise DeskAccountAuditError("tolerance cannot be negative")
    desks: set[str] = set()
    accounts: set[str] = set()
    rows: list[dict[str, object]] = []
    gaps: list[dict[str, str]] = []
    as_of_values = {snapshot.as_of for snapshot in snapshots}
    if len(as_of_values) != 1:
        raise DeskAccountAuditError("all desk snapshots must share one as-of date")
    try:
        as_of = date.fromisoformat(next(iter(as_of_values)))
    except (ValueError, StopIteration) as exc:
        raise DeskAccountAuditError("as-of date must be ISO calendar date") from exc

    for snapshot in sorted(snapshots, key=lambda row: row.desk_id):
        if not all(isinstance(value, str) and value.strip() for value in
                   (snapshot.desk_id, snapshot.account_id, snapshot.source_ref)):
            raise DeskAccountAuditError("desk, account and source reference are required")
        if snapshot.desk_id in desks or snapshot.account_id in accounts:
            raise DeskAccountAuditError("each desk and isolated paper account must be unique")
        desks.add(snapshot.desk_id)
        accounts.add(snapshot.account_id)
        try:
            period_start = date.fromisoformat(snapshot.period_start)
        except (TypeError, ValueError) as exc:
            raise DeskAccountAuditError("return period start must be ISO calendar date") from exc
        if period_start >= as_of:
            raise DeskAccountAuditError("return period start must precede the shared as-of date")
        if snapshot.currency != "INR":
            raise DeskAccountAuditError("v1 audit supports INR accounts only")
        _hash(snapshot.source_sha256, "account source hash")
        cash, nav = _amount(snapshot.cash, "cash"), _amount(snapshot.nav, "NAV")
        opening = _amount(snapshot.opening_nav, "opening NAV")
        flows = _amount(snapshot.external_flows, "external flows")
        if opening <= 0 or nav < 0:
            raise DeskAccountAuditError("opening NAV must be positive and ending NAV non-negative")
        positions = [row.normalized() for row in snapshot.positions]
        if len({row["position_id"] for row in positions}) != len(positions):
            raise DeskAccountAuditError("position IDs must be unique within a desk")
        marked_value = sum((_amount(row["nav_contribution_inr"], "NAV contribution")
                            for row in positions), Decimal(0))
        receivables = _amount(snapshot.cash_receivables, "cash receivables")
        if receivables < 0:
            raise DeskAccountAuditError("cash receivables cannot be negative")
        if abs(cash + receivables + marked_value - nav) > tolerance:
            raise DeskAccountAuditError("cash, receivables and NAV-contributing positions do not reconcile to NAV")
        net_pnl = nav - opening - flows
        pending = None if snapshot.pending_instructions is None else [
            row.normalized() for row in snapshot.pending_instructions]
        if pending is None:
            gaps.append({"desk_id": snapshot.desk_id, "gap": "PENDING_INSTRUCTION_SOURCE_MISSING"})
        elif len({row["instruction_id"] for row in pending}) != len(pending):
            raise DeskAccountAuditError("pending instruction IDs must be unique within a desk")
        unresolved = None if snapshot.unresolved_positions is None else [
            row.normalized() for row in snapshot.unresolved_positions]
        if unresolved is None:
            gaps.append({"desk_id": snapshot.desk_id, "gap": "UNRESOLVED_POSITION_SOURCE_MISSING"})
        elif unresolved:
            if len({row["unresolved_id"] for row in unresolved}) != len(unresolved):
                raise DeskAccountAuditError("unresolved position IDs must be unique within a desk")
            gaps.append({"desk_id": snapshot.desk_id, "gap": "UNRESOLVED_LEGACY_POSITIONS"})
        units: dict[str, str] | None = None
        if snapshot.settled_units is not None:
            units = {}
            for instrument, raw_quantity in snapshot.settled_units:
                if not instrument.strip() or instrument in units:
                    raise DeskAccountAuditError("settled-unit instrument IDs must be nonempty and unique")
                units[instrument] = str(_amount(raw_quantity, "settled units"))
        else:
            gaps.append({"desk_id": snapshot.desk_id, "gap": "SETTLED_UNIT_SOURCE_MISSING"})
        _hash(snapshot.source_sha256, "account source hash")
        rows.append({"desk_id": snapshot.desk_id, "account_id": snapshot.account_id,
                     "as_of": snapshot.as_of, "period_start": snapshot.period_start,
                     "currency": snapshot.currency,
                     "cash_inr": str(cash), "nav_inr": str(nav),
                     "cash_receivables_inr": str(receivables),
                     "opening_nav_inr": str(opening), "external_flows_inr": str(flows),
                     "net_pnl_inr": str(net_pnl), "net_return": str(net_pnl / opening),
                     "settled_units": units, "positions": positions,
                     "pending_instructions": pending, "unresolved_positions": unresolved,
                     "source_ref": snapshot.source_ref,
                     "source_sha256": snapshot.source_sha256})

    body: dict[str, object] = {"schema": "fb.desk_account_audit.v1", "report_id": report_id.strip(),
        "as_of": next(iter(as_of_values)), "desk_count": len(rows), "desks": rows,
        "completeness": "COMPLETE" if not gaps else "INCOMPLETE", "gaps": gaps,
        "tolerance_inr": str(tolerance),
        "limitations": ["Source hashes are caller-supplied and not independently authenticated.",
                        "Pending instruction and settled-unit completeness depends on supplied source feeds."]}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    return body


def snapshot_from_canonical_ledger(*, ledger: CanonicalPortfolioLedger, desk_id: str,
                                   account_id: str, as_of: str, period_start: str,
                                   opening_nav: Decimal | int | str,
                                   external_flows: Decimal | int | str,
                                   settled_units: tuple[tuple[str, Decimal | int | str], ...] | None,
                                   pending_instructions: tuple[PendingInstruction, ...] | None,
                                   source_ref: str | None = None) -> DeskAccountSnapshot:
    """Project one isolated canonical paper account into the desk-audit contract.

    Opening NAV and period flows, settled MF units, and open/pending orders remain
    separately sourced inputs because the canonical fill ledger does not own them.
    """
    integrity = ledger.integrity_report(account_id)
    if integrity.get("invalid_sequences"):
        raise DeskAccountAuditError("canonical ledger integrity check failed for this account")
    events = ledger.events(account_id, as_of=as_of)
    if not events:
        raise DeskAccountAuditError("canonical ledger has no events for the requested desk account")
    source_sha256 = str(integrity["report_sha256"])
    projection = ledger.snapshot(account_id, as_of=as_of)
    try:
        as_of_date = date.fromisoformat(as_of[:10]).isoformat()
        if any(currency != "INR" and _amount(value, "non-INR canonical cash") != 0
               for currency, value in projection["cash"].items()):
            raise DeskAccountAuditError("canonical account contains non-INR cash")
        cash = _amount(projection["cash"].get("INR", 0), "canonical INR cash")
        receivables = sum((_amount(row["amount"], "canonical INR receivable")
                           for row in projection["cash_receivables"]
                           if row["currency"] == "INR"), Decimal(0))
        if any(row["currency"] != "INR" for row in projection["cash_receivables"]):
            raise DeskAccountAuditError("canonical ledger contains non-INR receivables")
        unresolved_positions = tuple(UnresolvedDeskPosition(
            unresolved_id=str(row["source_event_id"]), instrument_id=str(row["instrument_id"]),
            asset_class=str(row["asset_class"]), reported_quantity=row["quantity"],
            source_ref=f"{source_ref or 'canonical-ledger'}:{row['source_event_id']}",
            source_sha256=str(row["source_sha256"]),
        ) for row in projection["unresolved_positions"])
        positions: list[DeskPosition] = []
        for row in projection["positions"]:
            if row["currency"] != "INR":
                raise DeskAccountAuditError("canonical account contains a non-INR position without FX conversion")
            quantity = _amount(row["quantity"], "canonical position quantity")
            if not quantity:
                continue
            mark = row["mark"]
            if mark is None:
                raise DeskAccountAuditError("canonical open position lacks an as-of mark")
            mark_value = _amount(mark, "canonical position mark")
            multiplier = _amount(row["multiplier"], "canonical position multiplier")
            exposure = quantity * mark_value * multiplier
            asset_class = str(row["asset_class"])
            if asset_class == "FUTURE":
                nav_contribution = row["unrealized_pnl"]
                if nav_contribution is None:
                    raise DeskAccountAuditError("canonical future lacks variation-margin NAV evidence")
                basis = "FUTURES_VARIATION_MARGIN"
            else:
                nav_contribution = exposure
                basis = "CASH_ASSET_MARK_TO_MARKET"
            identity = f"{asset_class}:{row['instrument_id']}:{','.join(row['sleeves'])}"
            positions.append(DeskPosition(
                position_id=identity, instrument_id=str(row["instrument_id"]), asset_class=asset_class,
                quantity=quantity, mark_inr=mark_value, multiplier=multiplier,
                exposure_inr=exposure, nav_contribution_inr=nav_contribution,
                valuation_basis=basis, source_ref=f"{source_ref or 'canonical-ledger'}:{identity}",
                source_sha256=source_sha256,
            ))
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, DeskAccountAuditError):
            raise
        raise DeskAccountAuditError("canonical ledger projection is incomplete or malformed") from exc
    nav = cash + receivables + sum(
        (_amount(position.nav_contribution_inr, "position NAV contribution") for position in positions),
        Decimal(0),
    )
    return DeskAccountSnapshot(
        desk_id=desk_id, account_id=account_id, as_of=as_of_date, period_start=period_start,
        currency="INR", cash=cash, cash_receivables=receivables, nav=nav,
        opening_nav=opening_nav, external_flows=external_flows, settled_units=settled_units,
        positions=tuple(positions), pending_instructions=pending_instructions,
        unresolved_positions=unresolved_positions,
        source_ref=source_ref or f"canonical-ledger:{account_id}", source_sha256=source_sha256,
    )


__all__ = ["DeskAccountAuditError", "DeskAccountSnapshot", "DeskPosition",
           "PendingInstruction", "UnresolvedDeskPosition", "build_desk_account_audit",
           "snapshot_from_canonical_ledger"]
