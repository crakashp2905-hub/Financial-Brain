"""Build a paired net-return comparison from a frozen baseline-input JSON file.

Input schema: ``fb.matched_baseline_input.v1`` with ``manifest`` and ``rows`` fields.
The source rows must be independently produced, cost-net session returns for the same
frozen sessions and capital policy. This command does not fetch or simulate market data.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from financial_brain.evaluation.matched_baselines import compare_matched_baselines


def build_report(payload: dict[str, Any]) -> dict[str, Any]:
    if set(payload) != {"schema", "manifest", "rows"}:
        raise ValueError("input must contain exactly schema, manifest and rows")
    if payload["schema"] != "fb.matched_baseline_input.v1":
        raise ValueError("unsupported matched-baseline input schema")
    if not isinstance(payload["manifest"], dict) or not isinstance(payload["rows"], list):
        raise ValueError("manifest must be an object and rows must be a list")
    return compare_matched_baselines(manifest=payload["manifest"], rows=payload["rows"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="frozen cost-net session-arm input JSON")
    parser.add_argument("output", type=Path, help="destination for the comparison report")
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    report = build_report(payload)
    output = args.output.resolve()
    if output == args.input.resolve():
        raise ValueError("report output cannot overwrite the frozen input")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                      encoding="utf-8", newline="\n")
    print(f"wrote {output} ({report['paired_sessions']} paired sessions; exploratory only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
