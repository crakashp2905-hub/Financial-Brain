"""Validate and export reproducible paper economics, trade, and source evidence."""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .evidence_bundle import EvidenceBundleReport, export_evidence_bundle


class EconomicEvidencePackageError(ValueError):
    """Incomplete, inconsistent, or untraceable economic evidence package."""


_DATASETS = (
    "equity_series", "fee_lines", "trades", "rejected_opportunities", "open_marks",
    "data_source_access",
)
_SHA256_LENGTH = 64
_TRADE_STATES = {"FILLED", "PARTIAL_FILL", "NO_FILL", "CANCELLED", "REJECTED", "UNKNOWN"}


@dataclass(frozen=True, slots=True)
class EconomicEvidencePackageReport:
    bundle: EvidenceBundleReport
    package_manifest_sha256: str
    dataset_counts: Mapping[str, int]


def _sha256(value: object) -> bool:
    return (isinstance(value, str) and len(value) == _SHA256_LENGTH
            and all(character in "0123456789abcdef" for character in value))


def _finite_number(row: Mapping[str, object], field: str, *, nonnegative: bool = False) -> float:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EconomicEvidencePackageError(f"{field} must be finite numeric data")
    if nonnegative and value < 0:
        raise EconomicEvidencePackageError(f"{field} cannot be negative")
    return float(value)


def _utc_timestamp(row: Mapping[str, object], field: str) -> datetime:
    value = row.get(field)
    if not isinstance(value, str):
        raise EconomicEvidencePackageError(f"{field} must be an ISO timestamp")
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise EconomicEvidencePackageError(f"{field} must be an ISO timestamp") from error
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise EconomicEvidencePackageError(f"{field} must include a timezone")
    return instant


def _validate_rows(name: str, raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        raise EconomicEvidencePackageError(f"{name} must be an explicit row sequence, including when empty")
    rows = []
    for row in raw:
        if not isinstance(row, Mapping) or any(not isinstance(key, str) for key in row):
            raise EconomicEvidencePackageError(f"{name} contains a non-object row or non-string field")
        item = dict(row)
        try:
            json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise EconomicEvidencePackageError(f"{name} contains non-JSON or non-finite data") from error
        if not _sha256(item.get("source_sha256")):
            raise EconomicEvidencePackageError(f"every {name} row requires source_sha256")
        rows.append(item)
    return rows


def _unique(rows: list[dict[str, object]], field: str, dataset: str) -> None:
    ids = [row.get(field) for row in rows]
    if any(not isinstance(value, str) or not value.strip() for value in ids):
        raise EconomicEvidencePackageError(f"every {dataset} row needs a non-empty {field}")
    if len(ids) != len(set(ids)):
        raise EconomicEvidencePackageError(f"{dataset} {field} values must be unique")


def validate_economic_evidence_records(
    records: Mapping[str, Sequence[Mapping[str, object]]],
) -> dict[str, list[dict[str, object]]]:
    """Validate six required datasets and reconcile every daily equity/cost movement.

    Source digests are syntax checked only. This function does not authenticate the source or
    infer missing rows; completeness must be established by the caller's frozen session manifest.
    """
    if not isinstance(records, Mapping) or set(records) != set(_DATASETS):
        raise EconomicEvidencePackageError(f"records must explicitly provide exactly these datasets: {_DATASETS}")
    rows = {name: _validate_rows(name, records[name]) for name in _DATASETS}

    equity = rows["equity_series"]
    if not equity:
        raise EconomicEvidencePackageError("raw equity series cannot be empty")
    _unique(equity, "session_date", "equity_series")
    _unique(rows["fee_lines"], "fee_line_id", "fee_lines")
    equity.sort(key=lambda row: str(row["session_date"]))
    session_costs: dict[str, float] = defaultdict(float)
    for line in rows["fee_lines"]:
        _unique([line], "fee_line_id", "fee_lines")
        day = line.get("session_date")
        if not isinstance(day, str):
            raise EconomicEvidencePackageError("fee lines require session_date")
        amount = _finite_number(line, "amount_inr", nonnegative=True)
        category = line.get("cost_category")
        if not isinstance(category, str) or not category.strip():
            raise EconomicEvidencePackageError("fee lines require a cost_category")
        session_costs[day] += amount

    previous_close: float | None = None
    equity_dates: set[str] = set()
    for row in equity:
        day_value = row.get("session_date")
        if not isinstance(day_value, str):
            raise EconomicEvidencePackageError("equity rows require ISO session_date")
        try:
            date.fromisoformat(day_value)
        except ValueError as error:
            raise EconomicEvidencePackageError("equity session_date must be an ISO date") from error
        equity_dates.add(day_value)
        opening = _finite_number(row, "opening_equity_inr")
        closing = _finite_number(row, "closing_equity_inr")
        gross = _finite_number(row, "gross_pnl_inr")
        costs = _finite_number(row, "total_costs_inr", nonnegative=True)
        net = _finite_number(row, "net_pnl_inr")
        flows = _finite_number(row, "external_flows_inr")
        if opening <= 0 or closing <= 0:
            raise EconomicEvidencePackageError("opening and closing equity must be positive")
        if not math.isclose(gross - costs, net, rel_tol=1e-9, abs_tol=0.01):
            raise EconomicEvidencePackageError(f"gross less costs does not reconcile to net P&L for {day_value}")
        if not math.isclose(opening + net + flows, closing, rel_tol=1e-9, abs_tol=0.01):
            raise EconomicEvidencePackageError(f"equity movement does not reconcile for {day_value}")
        if not math.isclose(session_costs.get(day_value, 0.0), costs, rel_tol=1e-9, abs_tol=0.01):
            raise EconomicEvidencePackageError(f"itemized fee lines do not reconcile to total costs for {day_value}")
        if previous_close is not None and not math.isclose(opening, previous_close, rel_tol=1e-9, abs_tol=0.01):
            raise EconomicEvidencePackageError(f"consecutive opening/closing equity does not reconcile at {day_value}")
        previous_close = closing
    if set(session_costs) - equity_dates:
        raise EconomicEvidencePackageError("fee lines contain sessions absent from the raw equity series")

    _unique(rows["trades"], "trade_id", "trades")
    for row in rows["trades"]:
        if row.get("outcome") not in _TRADE_STATES:
            raise EconomicEvidencePackageError("every trade/order record needs a recognized explicit outcome")
        _utc_timestamp(row, "decision_at_utc")
        if row.get("outcome") in {"FILLED", "PARTIAL_FILL"}:
            _utc_timestamp(row, "fill_at_utc")
    _unique(rows["rejected_opportunities"], "opportunity_id", "rejected_opportunities")
    for row in rows["rejected_opportunities"]:
        _utc_timestamp(row, "decision_at_utc")
        if not isinstance(row.get("reason"), str) or not str(row["reason"]).strip():
            raise EconomicEvidencePackageError("rejected opportunities require a reason")
    _unique(rows["open_marks"], "mark_id", "open_marks")
    for row in rows["open_marks"]:
        if not isinstance(row.get("position_id"), str) or not str(row["position_id"]).strip():
            raise EconomicEvidencePackageError("open marks require position_id")
        marked_at = _utc_timestamp(row, "marked_at_utc")
        source_available_at = _utc_timestamp(row, "source_available_at_utc")
        if source_available_at > marked_at:
            raise EconomicEvidencePackageError("open mark source cannot become available after its valuation time")
        if _finite_number(row, "mark_price") <= 0:
            raise EconomicEvidencePackageError("open mark price must be positive")
    _unique(rows["data_source_access"], "access_id", "data_source_access")
    if not rows["data_source_access"]:
        raise EconomicEvidencePackageError("at least one dated data-source access record is required")
    for row in rows["data_source_access"]:
        for field in ("source_id", "dataset", "usage", "permission_reference"):
            if not isinstance(row.get(field), str) or not str(row[field]).strip():
                raise EconomicEvidencePackageError(f"data-source access rows require {field}")
        accessed_at = _utc_timestamp(row, "accessed_at_utc")
        effective_from = _utc_timestamp(row, "effective_from_utc")
        if accessed_at < effective_from:
            raise EconomicEvidencePackageError("data access predates the permission effective period")
        if row.get("effective_until_utc") is not None:
            effective_until = _utc_timestamp(row, "effective_until_utc")
            if accessed_at > effective_until:
                raise EconomicEvidencePackageError("data access is outside the permission effective period")
        if not _sha256(row.get("permission_source_sha256")):
            raise EconomicEvidencePackageError("data-source access requires permission_source_sha256")
    return rows


def build_economic_evidence_payload(
    records: Mapping[str, Sequence[Mapping[str, object]]],
) -> tuple[dict[str, bytes], dict[str, object]]:
    """Return canonical JSONL datasets and a content-addressed package manifest."""
    rows = validate_economic_evidence_records(records)
    payloads: dict[str, bytes] = {}
    dataset_entries = []
    for dataset in _DATASETS:
        content = b"".join(
            json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       allow_nan=False).encode("utf-8") + b"\n"
            for row in rows[dataset]
        )
        path = f"data/{dataset}.jsonl"
        payloads[path] = content
        dataset_entries.append({"dataset": dataset, "path": path, "row_count": len(rows[dataset]),
                               "sha256": hashlib.sha256(content).hexdigest()})
    manifest_body: dict[str, object] = {
        "schema": "fb.economic-evidence-package.v1",
        "reconciliation": {
            "session_equity_gross_less_costs_equals_net": True,
            "opening_equity_plus_net_and_external_flows_equals_closing": True,
            "fee_lines_reconcile_to_daily_total_costs": True,
            "consecutive_equity_snapshots_reconcile": True,
        },
        "datasets": dataset_entries,
        "source_authentication": "SOURCE_HASHES_ARE_RECORDED_BUT_NOT_AUTHENTICATED_HERE",
    }
    manifest_hash = hashlib.sha256(json.dumps(
        manifest_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()
    manifest = manifest_body | {"package_manifest_sha256": manifest_hash}
    payloads["ECONOMIC_MANIFEST.json"] = (json.dumps(
        manifest, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    return payloads, manifest


def export_economic_evidence_package(
    *, records: Mapping[str, Sequence[Mapping[str, object]]], output: Path,
    reproduction_command: tuple[str, ...] = (),
) -> EconomicEvidencePackageReport:
    """Export all required raw evidence through the deterministic, hash-verifiable ZIP writer."""
    payloads, manifest = build_economic_evidence_payload(records)
    with tempfile.TemporaryDirectory(prefix="fb-economic-evidence-") as directory:
        root = Path(directory)
        files: dict[str, Path] = {}
        for name, content in payloads.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            files[name] = path
        bundle = export_evidence_bundle(files=files, output=output,
                                        reproduction_command=reproduction_command)
    return EconomicEvidencePackageReport(
        bundle=bundle,
        package_manifest_sha256=str(manifest["package_manifest_sha256"]),
        dataset_counts={name: len(records[name]) for name in _DATASETS},
    )
