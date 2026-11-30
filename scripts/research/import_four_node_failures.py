"""Seed a local SQLite failure memory from the preserved Four-Node v1 results."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from financial_brain.research.failure_memory import import_four_node_grid


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("grid", type=Path, help="preserved Four-Node grid.json")
    parser.add_argument("database", type=Path, help="destination SQLite failure-memory database")
    args = parser.parse_args()
    count = import_four_node_grid(args.grid, args.database, recorded_at=datetime.now(timezone.utc))
    print(f"imported {count} exact failed variants; historical TEST metrics remain contaminated")


if __name__ == "__main__":
    main()
