"""Evidence-aware consolidation report for cross-desk paper capital and exposures.

Returns are combined only inside an identical declared period and return-basis cohort,
and only for caller-classified OBSERVED_PAPER rows with source hashes. Hypothetical and
unverified returns are listed as exclusions. Position and capital records use stable IDs:
byte-equivalent duplicates are counted once, while conflicting reuse fails closed. This is
a report builder, not a live account connector or an independent attestation service.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal, cast
from collections.abc import Mapping


class CapitalAllocationReportError(ValueError):
    """Invalid or conflicting desk, return, capital or exposure input."""


EvidenceClass = Literal["OBSERVED_PAPER", "HYPOTHETICAL", "UNVERIFIED"]
_HEX = set("0123456789abcdef")


def _money(value: object, label: str, *, positive: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise CapitalAllocationReportError(f"{label} must be Decimal, integer or decimal text")
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise CapitalAllocationReportError(f"{label} must be a finite decimal") from exc
    if not result.is_finite() or (positive and result <= 0):
        raise CapitalAllocationReportError(f"{label} must be finite" + (" and positive" if positive else ""))
    return result


def _sha(value: str, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
        raise CapitalAllocationReportError(f"{label} must be lowercase SHA-256")
    return value


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


@dataclass(frozen=True, slots=True)
class PositionExposure:
    """A source-position-level signed exposure contribution in INR."""

    position_id: str
    exposure_key: str
    signed_inr: Decimal | int | str
    gross_inr: Decimal | int | str
    source_ref: str
    source_sha256: str

    def normalized(self) -> dict[str, str]:
        if not self.position_id.strip() or not self.source_ref.strip():
            raise CapitalAllocationReportError("position ID and source reference are required")
        key = self.exposure_key.strip().upper()
        namespace, separator, name = key.partition(":")
        if not separator or not namespace or not name or any(char.isspace() for char in key):
            raise CapitalAllocationReportError("exposure key must be a canonical namespace:value")
        signed = _money(self.signed_inr, "signed exposure")
        gross = _money(self.gross_inr, "gross exposure")
        if gross < abs(signed):
            raise CapitalAllocationReportError("gross exposure cannot be less than absolute signed exposure")
        return {"position_id": self.position_id.strip(), "exposure_key": key,
                "signed_inr": _decimal_text(signed), "gross_inr": _decimal_text(gross),
                "source_ref": self.source_ref.strip(),
                "source_sha256": _sha(self.source_sha256, "position source hash")}


@dataclass(frozen=True, slots=True)
class CapitalAllocationInput:
    """One desk's capital, return and position snapshot at a report cut."""

    desk_id: str
    capital_allocation_id: str
    allocated_capital_inr: Decimal | int | str
    return_record_id: str
    period_start: str
    period_end: str
    return_basis_sha256: str
    evidence_class: EvidenceClass
    net_pnl_inr: Decimal | int | str | None
    source_sha256: str
    positions: tuple[PositionExposure, ...]
    unresolved_gross_inr: Decimal | int | str = 0
    unresolved_position_id: str | None = None
    unresolved_source_ref: str | None = None

    def normalized(self) -> dict[str, object]:
        if any(not isinstance(value, str) or not value.strip() for value in
               (self.desk_id, self.capital_allocation_id, self.return_record_id,
                self.period_start, self.period_end)):
            raise CapitalAllocationReportError("desk, capital, return and period IDs are required")
        try:
            start, end = date.fromisoformat(self.period_start), date.fromisoformat(self.period_end)
        except ValueError as exc:
            raise CapitalAllocationReportError("return period bounds must be ISO calendar dates") from exc
        if end <= start:
            raise CapitalAllocationReportError("return period end must follow period start")
        if self.evidence_class not in {"OBSERVED_PAPER", "HYPOTHETICAL", "UNVERIFIED"}:
            raise CapitalAllocationReportError("unsupported return evidence class")
        capital = _money(self.allocated_capital_inr, "allocated capital", positive=True)
        pnl = None if self.net_pnl_inr is None else _money(self.net_pnl_inr, "net P&L")
        unresolved = _money(self.unresolved_gross_inr, "unresolved gross exposure")
        if unresolved < 0:
            raise CapitalAllocationReportError("unresolved gross exposure cannot be negative")
        if unresolved and (not self.unresolved_position_id or not self.unresolved_source_ref):
            raise CapitalAllocationReportError("unresolved exposure needs a stable ID and source reference")
        if not isinstance(self.positions, tuple):
            raise CapitalAllocationReportError("positions must be an immutable tuple")
        positions = [row.normalized() for row in self.positions]
        ids = [row["position_id"] for row in positions]
        if len(ids) != len(set(ids)):
            raise CapitalAllocationReportError("position IDs must be unique within a desk snapshot")
        return {"desk_id": self.desk_id.strip(), "capital_allocation_id": self.capital_allocation_id.strip(),
                "allocated_capital_inr": _decimal_text(capital),
                "return_record_id": self.return_record_id.strip(),
                "period_start": self.period_start, "period_end": self.period_end,
                "return_basis_sha256": _sha(self.return_basis_sha256, "return basis hash"),
                "evidence_class": self.evidence_class,
                "net_pnl_inr": None if pnl is None else _decimal_text(pnl),
                "source_sha256": _sha(self.source_sha256, "desk source hash"),
                "positions": positions, "unresolved_gross_inr": _decimal_text(unresolved),
                "unresolved_position_id": self.unresolved_position_id,
                "unresolved_source_ref": self.unresolved_source_ref}


@dataclass(frozen=True, slots=True)
class DeskAuditCapitalContext:
    """Governed allocation and comparable-return metadata for one audited desk."""

    desk_id: str
    capital_allocation_id: str
    allocated_capital_inr: Decimal | int | str
    return_record_id: str
    return_basis_sha256: str
    evidence_class: EvidenceClass


def capital_allocation_inputs_from_desk_audit(
    *, audit_report: Mapping[str, object], contexts: tuple[DeskAuditCapitalContext, ...],
) -> tuple[CapitalAllocationInput, ...]:
    """Translate a complete, checksum-valid per-desk audit into allocation inputs.

    Unresolved positions or missing unit/order source cuts block conversion. Context
    explicitly supplies capital, return basis and evidence class; this adapter does
    not authenticate those declarations or promote caller data to observed evidence.
    """
    if audit_report.get("schema") != "fb.desk_account_audit.v1":
        raise CapitalAllocationReportError("unsupported desk account audit schema")
    if audit_report.get("completeness") != "COMPLETE":
        raise CapitalAllocationReportError("incomplete desk account audits cannot be consolidated")
    report_hash = audit_report.get("report_sha256")
    body = {key: value for key, value in audit_report.items() if key != "report_sha256"}
    expected_hash = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    if report_hash != expected_hash:
        raise CapitalAllocationReportError("desk audit report checksum is invalid")
    raw_desks = audit_report.get("desks")
    if not isinstance(raw_desks, list) or not raw_desks:
        raise CapitalAllocationReportError("desk audit report has no desk rows")
    context_by_desk = {context.desk_id: context for context in contexts}
    if len(context_by_desk) != len(contexts):
        raise CapitalAllocationReportError("desk capital contexts must be unique")
    desk_ids = {str(row.get("desk_id")) for row in raw_desks if isinstance(row, dict)}
    if len(desk_ids) != len(raw_desks) or desk_ids != set(context_by_desk):
        raise CapitalAllocationReportError("desk contexts must exactly match audit rows")

    allocations: list[CapitalAllocationInput] = []
    for raw in raw_desks:
        if not isinstance(raw, dict):
            raise CapitalAllocationReportError("desk audit row is malformed")
        desk_id = str(raw["desk_id"])
        if raw.get("unresolved_positions"):
            raise CapitalAllocationReportError(f"unresolved positions block combined exposure: {desk_id}")
        positions_value = raw.get("positions")
        if not isinstance(positions_value, list):
            raise CapitalAllocationReportError("desk audit positions are malformed")
        positions: list[PositionExposure] = []
        for position in positions_value:
            if not isinstance(position, dict):
                raise CapitalAllocationReportError("desk audit position is malformed")
            exposure = _money(position.get("exposure_inr"), "desk position exposure")
            asset_class = str(position.get("asset_class", "")).upper()
            instrument_id = str(position.get("instrument_id", "")).upper()
            positions.append(PositionExposure(
                position_id=str(position.get("position_id", "")),
                exposure_key=f"{asset_class}:{instrument_id}",
                signed_inr=exposure, gross_inr=abs(exposure),
                source_ref=str(position.get("source_ref", "")),
                source_sha256=str(position.get("source_sha256", "")),
            ))
        context = context_by_desk[desk_id]
        allocations.append(CapitalAllocationInput(
            desk_id=desk_id, capital_allocation_id=context.capital_allocation_id,
            allocated_capital_inr=context.allocated_capital_inr,
            return_record_id=context.return_record_id,
            period_start=str(raw.get("period_start", "")), period_end=str(raw.get("as_of", "")),
            return_basis_sha256=context.return_basis_sha256,
            evidence_class=context.evidence_class,
            net_pnl_inr=cast(str, raw.get("net_pnl_inr")),
            source_sha256=str(raw.get("source_sha256", "")), positions=tuple(positions),
        ))
    return tuple(allocations)


def build_capital_allocation_report(*, report_id: str,
                                    allocations: tuple[CapitalAllocationInput, ...]) -> dict[str, object]:
    """Build a deterministic report without mixing hypothetical or incomparable returns.

    Stable position IDs deduplicate repeated cross-desk records only when the full
    canonical source row is identical. All distinct positions remain in gross exposure;
    opposite signed exposures net only in the net exposure view.
    """
    if not report_id.strip() or not allocations:
        raise CapitalAllocationReportError("report ID and at least one desk allocation are required")
    if len({row.desk_id for row in allocations}) != len(allocations):
        raise CapitalAllocationReportError("desk IDs must be unique in one report")
    rows = [row.normalized() for row in allocations]
    position_by_id: dict[str, dict[str, str]] = {}
    duplicated_positions = 0
    unresolved_by_id: dict[str, tuple[str, str]] = {}
    duplicated_unresolved = 0
    net: dict[str, Decimal] = {}
    gross: dict[str, Decimal] = {}
    unresolved_gross_total = Decimal("0")
    excluded_exposures: list[dict[str, str]] = []
    for row in rows:
        if row["evidence_class"] != "OBSERVED_PAPER":
            if row["positions"] or Decimal(str(row["unresolved_gross_inr"])):
                excluded_exposures.append({"desk_id": str(row["desk_id"]),
                                           "reason": f"EXPOSURE_EVIDENCE_{row['evidence_class']}"})
            continue
        position_rows = row["positions"]
        if not isinstance(position_rows, list):
            raise CapitalAllocationReportError("normalized position rows are malformed")
        for position_value in position_rows:
            if not isinstance(position_value, dict):
                raise CapitalAllocationReportError("normalized position row is malformed")
            pos = cast(dict[str, str], position_value)
            position_id = str(pos["position_id"])
            previous = position_by_id.get(position_id)
            if previous is not None:
                if previous != pos:
                    raise CapitalAllocationReportError(
                        f"duplicate position ID has conflicting source/exposure data: {position_id}")
                duplicated_positions += 1
                continue
            position_by_id[position_id] = pos
            key = str(pos["exposure_key"])
            net[key] = net.get(key, Decimal("0")) + Decimal(str(pos["signed_inr"]))
            gross[key] = gross.get(key, Decimal("0")) + Decimal(str(pos["gross_inr"]))
        unresolved = Decimal(str(row["unresolved_gross_inr"]))
        if unresolved:
            identity = str(row["unresolved_position_id"])
            source = str(row["unresolved_source_ref"])
            prior = unresolved_by_id.get(identity)
            if prior is not None:
                if prior != (_decimal_text(unresolved), source):
                    raise CapitalAllocationReportError(
                        f"duplicate unresolved position ID conflicts: {identity}")
                duplicated_unresolved += 1
            else:
                unresolved_by_id[identity] = (_decimal_text(unresolved), source)
                unresolved_gross_total += unresolved

    capital_rows: dict[str, str] = {}
    for row in rows:
        if row["evidence_class"] != "OBSERVED_PAPER":
            continue
        identity = str(row["capital_allocation_id"])
        amount = str(row["allocated_capital_inr"])
        if identity in capital_rows and capital_rows[identity] != amount:
            raise CapitalAllocationReportError(f"capital allocation ID conflicts: {identity}")
        capital_rows[identity] = amount

    grouped: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    excluded: list[dict[str, str]] = []
    for row in rows:
        reason = None
        if row["evidence_class"] != "OBSERVED_PAPER":
            reason = f"RETURN_EVIDENCE_{row['evidence_class']}"
        elif row["net_pnl_inr"] is None:
            reason = "NET_PNL_MISSING"
        if reason:
            excluded.append({"desk_id": str(row["desk_id"]), "return_record_id": str(row["return_record_id"]),
                             "reason": reason})
            continue
        group = (str(row["period_start"]), str(row["period_end"]), str(row["return_basis_sha256"]))
        grouped.setdefault(group, []).append(row)

    return_groups = []
    for (period_start, period_end, basis), group_rows in sorted(grouped.items()):
        seen_returns: dict[str, tuple[str, str]] = {}
        capital_by_id: dict[str, Decimal] = {}
        duplicate_return_rows = 0
        pnl = Decimal("0")
        for row in group_rows:
            return_id = str(row["return_record_id"])
            value = (str(row["net_pnl_inr"]), str(row["source_sha256"]))
            if return_id in seen_returns:
                if seen_returns[return_id] != value:
                    raise CapitalAllocationReportError(f"return record ID conflicts: {return_id}")
                duplicate_return_rows += 1
            else:
                seen_returns[return_id] = value
                pnl += Decimal(value[0])
            capital_id = str(row["capital_allocation_id"])
            capital_by_id[capital_id] = Decimal(str(row["allocated_capital_inr"]))
        capital = sum(capital_by_id.values(), Decimal("0"))
        return_groups.append({"period_start": period_start, "period_end": period_end,
                              "return_basis_sha256": basis,
                              "desk_ids": sorted({str(row["desk_id"]) for row in group_rows}),
                              "net_pnl_inr": format(pnl, "f"),
                              "allocated_capital_inr": format(capital, "f"),
                              "net_return_fraction": format(pnl / capital, "f") if capital else None,
                              "duplicate_return_records_removed": duplicate_return_rows,
                              "return_record_count": len(seen_returns),
                              "capital_allocation_count": len(capital_by_id),
                              "evidence_class": "OBSERVED_PAPER",
                              "source_hashes": sorted({str(row["source_sha256"]) for row in group_rows})})

    body: dict[str, object] = {
        "schema": "fb.portfolio.combined-capital-allocation-report.v1",
        "report_id": report_id.strip(),
        "desk_count": len(rows),
        "desk_allocations": [{"desk_id": row["desk_id"],
                              "reported_allocated_capital_inr": row["allocated_capital_inr"],
                              "position_count": len(cast(list[dict[str, str]], row["positions"])),
                              "evidence_class": row["evidence_class"],
                              "period_start": row["period_start"], "period_end": row["period_end"]}
                             for row in sorted(rows, key=lambda value: str(value["desk_id"]))],
        "capital_allocation_count_after_dedup": len(capital_rows),
        "allocated_capital_inr_after_dedup": format(
            sum((Decimal(value) for value in capital_rows.values()), Decimal("0")), "f"),
        "consolidated_exposure": {
            "signed_net_inr_by_key": {key: format(value, "f") for key, value in sorted(net.items())},
            "gross_inr_by_key": {key: format(value, "f") for key, value in sorted(gross.items())},
            "known_gross_inr": format(sum(gross.values(), Decimal("0")), "f"),
            "unresolved_gross_inr": format(unresolved_gross_total, "f"),
            "unique_position_count": len(position_by_id) + len(unresolved_by_id),
            "duplicate_position_records_removed": duplicated_positions + duplicated_unresolved,
            "excluded_non_observed_exposure_books": sorted(excluded_exposures,
                                                            key=lambda value: value["desk_id"]),
            "source_refs": sorted({str(pos["source_ref"]) for pos in position_by_id.values()} |
                                   {source for _, source in unresolved_by_id.values()}),
            "netting_policy": "Signed exposures net by canonical key; gross includes each unique source position once.",
        },
        "comparable_observed_paper_return_groups": return_groups,
        "excluded_return_records": sorted(excluded, key=lambda value: (value["desk_id"], value["reason"])),
        "limitations": [
            "Evidence classes, source hashes, position IDs and return basis are supplied by callers and are not independently attested.",
            "This report consolidates only supplied snapshots; it does not establish that all desks/accounts are included or that the books reconcile.",
            "Hypothetical and unverified returns are excluded from comparable observed-paper return groups.",
        ],
        "report_status": "DATA_SUPPLIED_REPORT_NOT_ACCOUNT_RECONCILED",
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {**body, "report_sha256": hashlib.sha256(canonical.encode()).hexdigest()}


__all__ = ["CapitalAllocationInput", "CapitalAllocationReportError", "PositionExposure",
           "DeskAuditCapitalContext", "build_capital_allocation_report",
           "capital_allocation_inputs_from_desk_audit"]
