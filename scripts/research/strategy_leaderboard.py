"""Export current candidate lifecycle counts from a local research ledger."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from financial_brain.research.strategy_leaderboard import ResearchLeaderboard


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path, help="SQLite candidate lifecycle ledger")
    parser.add_argument("--output", type=Path, help="write JSON to a file instead of stdout")
    args = parser.parse_args()
    with ResearchLeaderboard(args.ledger) as board:
        if not board.audit():
            raise SystemExit("leaderboard hash-chain audit failed")
        rendered = json.dumps(board.report(generated_at=datetime.now(timezone.utc)),
                              indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
