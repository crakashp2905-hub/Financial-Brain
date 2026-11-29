"""Build a deterministic evidence-aware combined paper-capital report from frozen JSON.

The command reads supplied desk allocations and source-position exposures. It does not
fetch market/broker data, reconcile a live account, or authenticate input hashes.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_brain.portfolio.capital_allocation_report import (
    CapitalAllocationInput,
    PositionExposure,
    build_capital_allocation_report,
)


def build_report(payload: dict[str, Any]) -> dict[str, object]:
    if set(payload) != {"schema", "report_id", "allocations"}:
        raise ValueError("input must contain exactly schema, report_id and allocations")
    if payload["schema"] != "fb.capital_allocation_input.v1":
        raise ValueError("unsupported capital-allocation input schema")
    if not isinstance(payload["report_id"], str) or not payload["report_id"].strip():
        raise ValueError("report_id must be a non-empty string")
    if not isinstance(payload["allocations"], list) or not payload["allocations"]:
        raise ValueError("allocations must be a non-empty list")
    allocations = []
    required = {"desk_id", "capital_allocation_id", "allocated_capital_inr", "return_record_id",
                "period_start", "period_end", "return_basis_sha256", "evidence_class",
                "net_pnl_inr", "source_sha256", "positions", "unresolved_gross_inr",
                "unresolved_position_id", "unresolved_source_ref"}
    position_required = {"position_id", "exposure_key", "signed_inr", "gross_inr",
                         "source_ref", "source_sha256"}
    for index, row in enumerate(payload["allocations"]):
        if not isinstance(row, dict) or set(row) != required:
            raise ValueError(f"allocation {index} must contain exactly the documented allocation fields")
        if not isinstance(row["positions"], list):
            raise ValueError(f"allocation {index} positions must be a list")
        positions = []
        for pos_index, pos in enumerate(row["positions"]):
            if not isinstance(pos, dict) or set(pos) != position_required:
                raise ValueError(f"allocation {index} position {pos_index} has an invalid field set")
            positions.append(PositionExposure(**pos))
        values = {key: value for key, value in row.items() if key != "positions"}
        allocations.append(CapitalAllocationInput(**values, positions=tuple(positions)))
    return build_capital_allocation_report(report_id=payload["report_id"],
                                           allocations=tuple(allocations))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="frozen capital-allocation input JSON")
    parser.add_argument("output", type=Path, help="destination for the report JSON")
    args = parser.parse_args(argv)
    input_path, output_path = args.input.resolve(), args.output.resolve()
    if input_path == output_path:
        raise ValueError("report output cannot overwrite the frozen input")
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("input root must be a JSON object")
    report = build_report(payload)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                           encoding="utf-8", newline="\n")
    print(f"wrote {output_path} ({report['desk_count']} desks; data supplied, not account reconciled)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
