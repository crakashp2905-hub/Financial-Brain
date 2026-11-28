"""Reconcile missing-exit live-paper trade identities without exposing trade-level rows."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_brain.portfolio.legacy_open_trade_reconciliation import (
    build_legacy_open_trade_reconciliation,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-db", type=Path, required=True, help="read-only paper_live.duckdb")
    parser.add_argument("--canonical-ledger", type=Path, required=True,
                        help="read-only canonical portfolio SQLite database")
    parser.add_argument("--output", type=Path, help="optional sanitized JSON output path")
    args = parser.parse_args()
    report = build_legacy_open_trade_reconciliation(
        args.paper_db, args.canonical_ledger,
        captured_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    encoded = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8", newline="\n")
    print(encoded, end="")
    return 0 if report["identity_sets_match"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
