from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "docs/strategies/four_node/README.md"


def test_four_node_reuse_map_lists_existing_reuse_and_scope_gaps() -> None:
    document = README.read_text(encoding="utf-8")

    for label in (
        "## Reuse map (FB-2533)",
        "| Pivots |",
        "| SMMA |",
        "| Minute data |",
        "| Option candidate routing |",
        "| Option replay/fills |",
        "| Paper exits |",
        "not a complete Four-Node options system",
    ):
        assert label in document

    for relative_path in (
        "src/financial_brain/patterns/pivots.py",
        "src/financial_brain/kernel/indicators.py",
        "src/financial_brain/ingest/kite_minute.py",
        "src/financial_brain/paper/options_plan.py",
        "src/financial_brain/paper/options.py",
        "src/financial_brain/forward_edge/option_surface.py",
        "src/financial_brain/paper/options_runner.py",
        "src/financial_brain/decisions/exit_brain.py",
        "src/financial_brain/decisions/plan.py",
        "src/financial_brain/paper/options_exit.py",
    ):
        assert (ROOT / relative_path).is_file(), relative_path
