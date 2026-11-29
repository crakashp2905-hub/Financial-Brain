import hashlib
import json
from dataclasses import replace

import pytest

from financial_brain.forward_edge.delayed_rebalance import (
    DelayedRebalanceError,
    RankedRebalanceCandidate,
    evaluate_delayed_rebalances,
)


def _rows():
    return (
        RankedRebalanceCandidate("NSE:A", 1, 100_000, .04,
                                (100_000, 60_000, 20_000), (10, 20, 40)),
        RankedRebalanceCandidate("NSE:B", 2, 100_000, -.02,
                                (100_000, 100_000, 50_000), (10, 10, 20)),
    )


def _rank_hash(rows=None):
    chosen = rows or _rows()
    ranked = [{"instrument_id": row.instrument_id, "rank": row.rank}
              for row in sorted(chosen, key=lambda row: row.rank)]
    return hashlib.sha256(json.dumps(ranked, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _evaluate(rows=None):
    return evaluate_delayed_rebalances(
        universe_id="nifty500-2026-11-27", ranking_sha256=_rank_hash(rows),
        source_snapshot_sha256="a" * 64, candidates=rows or _rows(), delays_in_sessions=(0, 1, 3))


def test_delayed_rebalances_keep_decision_ranking_and_universe_fixed():
    report = _evaluate()
    assert report["ranking_and_universe_frozen_across_delays"] is True
    scenarios = report["scenarios"]
    assert [row["delay_sessions"] for row in scenarios] == [0, 1, 3]
    assert all(row["selected_instrument_order"] == ["NSE:A", "NSE:B"] for row in scenarios)
    assert [row["candidates"][0]["decision_time_rank"] for row in scenarios] == [1, 1, 1]
    assert scenarios[0]["filled_notional_inr"] == 200_000
    assert scenarios[1]["filled_notional_inr"] == 160_000
    assert scenarios[2]["missed_notional_inr"] == 130_000
    assert all(row["ranking_sha256"] == report["ranking_sha256"] for row in scenarios)
    assert len(report["report_sha256"]) == 64


def test_ex_post_returns_cannot_change_ranking_and_bad_rank_hash_fails():
    changed = tuple(replace(row, forward_gross_return=-.5 if row.rank == 1 else .5)
                    for row in _rows())
    report = _evaluate(changed)
    assert report["scenarios"][0]["selected_instrument_order"] == ["NSE:A", "NSE:B"]
    with pytest.raises(DelayedRebalanceError, match="ranking hash"):
        evaluate_delayed_rebalances(universe_id="nifty500-2026-11-27", ranking_sha256="b" * 64,
                                    source_snapshot_sha256="a" * 64, candidates=_rows(),
                                    delays_in_sessions=(0, 1, 3))


@pytest.mark.parametrize("change, message", [
    ({"rank": 1}, "contiguous"),
    ({"visible_capacity_by_delay_inr": (10,)}, "align"),
    ({"execution_cost_bps_by_delay": (0, -1, 0)}, "valid"),
])
def test_invalid_candidate_contract_fails_closed(change, message):
    rows = list(_rows())
    rows[1] = replace(rows[1], **change)
    with pytest.raises(DelayedRebalanceError, match=message):
        evaluate_delayed_rebalances(universe_id="nifty500-2026-11-27",
                                    ranking_sha256=_rank_hash(tuple(rows)),
                                    source_snapshot_sha256="a" * 64,
                                    candidates=tuple(rows), delays_in_sessions=(0, 1, 3))
