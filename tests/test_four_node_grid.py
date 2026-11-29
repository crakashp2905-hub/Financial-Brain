from __future__ import annotations

import numpy as np
import pytest
import json
from pathlib import Path

from scripts.research.four_node_grid import main, run_one
from financial_brain.strategies.four_node.backtest import all_variants


def test_grid_contains_all_128_rule_interpretations() -> None:
    assert len(all_variants()) == 128


def test_committed_study_stays_fail_labeled_and_marks_test_period_exploratory() -> None:
    root = Path(__file__).resolve().parents[1]
    artifact = json.loads((root / "docs/strategies/four_node/results/grid.json").read_text())
    assert len(artifact["variants"]) == 128
    assert all(row["DISCOVERY"]["mean_net_bps"] < 0 for row in artifact["variants"])
    assert all(row["VALIDATION"]["mean_net_bps"] < 0 for row in artifact["variants"])
    assert all("TEST" in row for row in artifact["variants"])
    report = (root / "docs/strategies/four_node/results/README.md").read_text(encoding="utf-8")
    assert "not isolated" in report
    assert "not independently rerunnable" in report


def test_grid_refuses_missing_or_empty_data_instead_of_writing_zero_results(tmp_path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        main(missing, tmp_path / "out", None)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="no minute-bar NPZ inputs"):
        main(empty, tmp_path / "out", None)
    assert not (tmp_path / "out").exists()


def test_grid_inputs_do_not_enable_pickle_execution(tmp_path) -> None:
    source = tmp_path / "object.npz"
    np.savez(source, days=np.array(["2020-01-01"]), o=np.array([object()], dtype=object),
             h=np.array([object()], dtype=object), l=np.array([object()], dtype=object),
             c=np.array([object()], dtype=object))
    with pytest.raises(ValueError, match="Object arrays cannot be loaded"):
        run_one(str(source))


def test_research_pass_truncates_test_data_and_selected_pass_limits_variant_and_exit(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    import scripts.research.four_node_grid as grid

    source = tmp_path / "synthetic.npz"
    days = np.array(["2020-01-02", "2022-01-03", "2024-01-02"])
    bars = np.zeros((3, 75), dtype=float)
    np.savez(source, days=days, o=bars, h=bars, l=bars, c=bars)
    variant = all_variants()[0]
    requested = []

    def fake_events(o, h, lo, c, cost, *, days, outcome_configs):
        requested.append((list(days), set(outcome_configs)))
        return [SimpleNamespace(day=i, bar=5, exits={config: (0.001, 1.0, 10)
                                                       for config in outcome_configs})
                for i in range(len(days))]

    monkeypatch.setattr(grid, "events_for", fake_events)
    monkeypatch.setattr(grid, "takes", lambda _event, _variant: True)
    monkeypatch.setattr(grid, "outcome", lambda _event, _variant: (0.001, 1.0, 10))

    research = grid.run_one(str(source), periods=("DISCOVERY", "VALIDATION"), variants=[variant])
    assert len(research[grid.variant_code(variant)]) == 2
    assert requested[-1][0] == ["2020-01-02", "2022-01-03"]

    test = grid.run_one(str(source), periods=("TEST",), variants=[variant])
    assert [row[1] for row in test[grid.variant_code(variant)]] == ["2024-01-02"]
    assert requested[-1][0] == days.tolist()
    assert len(requested[-1][1]) == 1


def test_grid_does_not_open_a_new_position_before_the_previous_exit(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    import scripts.research.four_node_grid as grid

    source = tmp_path / "synthetic.npz"
    bars = np.zeros((2, 75), dtype=float)
    np.savez(source, days=np.array(["2024-01-02", "2024-01-03"]), o=bars, h=bars, l=bars, c=bars)
    variant = all_variants()[0]
    events = [SimpleNamespace(day=0, bar=5), SimpleNamespace(day=0, bar=7),
              SimpleNamespace(day=0, bar=10), SimpleNamespace(day=1, bar=7)]
    monkeypatch.setattr(grid, "events_for", lambda *_args, **_kwargs: events)
    monkeypatch.setattr(grid, "takes", lambda _event, _variant: True)
    exits = {5: 9, 7: 9, 10: 13}
    monkeypatch.setattr(grid, "outcome", lambda event, _variant: (0.001, 1.0, exits[event.bar]))

    rows = grid.run_one(str(source), periods=("TEST",), variants=[variant])[grid.variant_code(variant)]
    assert [(row[1], row[4], row[5]) for row in rows] == [
        ("2024-01-02", 6, 9), ("2024-01-02", 11, 13), ("2024-01-03", 8, 9),
    ]


def test_full_grid_runs_test_for_only_single_preselected_candidate(monkeypatch, tmp_path) -> None:
    import scripts.research.four_node_grid as grid

    src, dst = tmp_path / "inputs", tmp_path / "out"
    src.mkdir()
    (src / "sample.npz").touch()
    selected = all_variants()[0]
    selected_code = grid.variant_code(selected)
    calls = []

    def fake_run_one(_path, *, periods, variants):
        calls.append((periods, [grid.variant_code(v) for v in variants]))
        if periods == ("TEST",):
            return {selected_code: [("sample", "2024-01-02", 0.001, 1.0, 6, 9)]}
        return {grid.variant_code(v): [("sample", "2020-01-02", 0.001, 1.0, 6, 9),
                                       ("sample", "2022-01-03", 0.001, 1.0, 6, 9)] for v in variants}

    class InlinePool:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def map(self, fn, tasks, chunksize=1):
            return [fn(task) for task in tasks]

    monkeypatch.setattr(grid, "run_one", fake_run_one)
    monkeypatch.setattr(grid, "select_test_candidate", lambda _table: selected_code)
    monkeypatch.setattr(grid, "ProcessPoolExecutor", InlinePool)

    grid.main(src, dst, None)
    artifact = json.loads((dst / "grid.json").read_text(encoding="utf-8"))
    test_rows = [row for row in artifact["variants"] if "TEST" in row]
    assert len(test_rows) == 1 and test_rows[0]["code"] == selected_code
    assert calls[0][0] == ("DISCOVERY", "VALIDATION") and len(calls[0][1]) == 128
    assert calls[1] == (("TEST",), [selected_code])
    assert artifact["protocol"]["test_period_variant_count"] == 1
