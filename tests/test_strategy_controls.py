from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from financial_brain.research.strategy_controls import (
    ControlKind, ControlResult, NetReturnBar, StrategyControl, StrategyControlError,
    compare_strategy_controls,
)


def _bars(net: float) -> tuple[NetReturnBar, ...]:
    origin = datetime(2025, 1, 1, tzinfo=UTC)
    return tuple(NetReturnBar(origin + timedelta(days=i), net + 0.001, 0.001, net)
                 for i in range(40))


def _controls(*, random_statistic: float = 2.0) -> tuple[StrategyControl, ...]:
    bars = _bars(0.01)
    return (
        StrategyControl("random-book", ControlKind.RANDOM_BOOK, bars, "a" * 64, "b" * 64,
            (0.1,) * 200, random_statistic, 10, 10,
            candidate_turnover=0.4, control_turnover=0.4,
            candidate_universe_sha256="6" * 64, control_universe_sha256="6" * 64),
        StrategyControl("time-shift-3", ControlKind.TIME_SHIFTED_SIGNAL, bars,
            "c" * 64, "d" * 64, time_shift_bars=3),
        StrategyControl("sector-neutral", ControlKind.SECTOR_NEUTRAL, bars,
            "e" * 64, "f" * 64, sector_map_sha256="1" * 64),
        StrategyControl("equal-turnover", ControlKind.EQUAL_TURNOVER, bars,
            "2" * 64, "3" * 64, candidate_turnover=0.4, control_turnover=0.4),
    )


def _compare(candidate: tuple[NetReturnBar, ...] | None = None,
             controls: tuple[StrategyControl, ...] | None = None):
    return compare_strategy_controls(candidate or _bars(0.02), controls or _controls(),
        candidate_manifest_sha256="4" * 64, evaluation_protocol_sha256="5" * 64)


def test_candidate_is_compared_with_all_four_net_matched_controls():
    report = _compare()
    assert report.passes_all_controls
    assert {row.kind for row in report.outcomes} == set(ControlKind)
    assert all(row.result is ControlResult.EXCEEDS for row in report.outcomes)
    assert all(row.confidence_interval_95[0] > 0 for row in report.outcomes)
    assert report.verify_hash()


def test_random_book_null_must_be_beaten_and_control_suite_cannot_omit_a_control():
    report = _compare(controls=_controls(random_statistic=0.0))
    random = next(row for row in report.outcomes if row.kind is ControlKind.RANDOM_BOOK)
    assert random.result is ControlResult.DOES_NOT_EXCEED
    assert not report.passes_all_controls
    with pytest.raises(StrategyControlError, match="exactly one run"):
        _compare(controls=_controls()[:-1])


def test_equal_turnover_size_and_transaction_cost_contracts_are_enforced():
    with pytest.raises(StrategyControlError, match="does not match"):
        replace(_controls()[-1], control_turnover=0.2)
    with pytest.raises(StrategyControlError, match="gross return minus costs"):
        NetReturnBar(datetime(2025, 1, 1, tzinfo=UTC), 0.02, 0.01, 0.02)


def test_control_periods_must_match_and_too_few_periods_are_inconclusive():
    different_period = list(_controls())
    different_period[1] = replace(different_period[1], observations=_bars(0.01)[1:])
    with pytest.raises(StrategyControlError, match="matched candidate periods"):
        _compare(controls=tuple(different_period))
    report = compare_strategy_controls(_bars(0.02)[:10], tuple(
        replace(row, observations=row.observations[:10]) for row in _controls()),
        candidate_manifest_sha256="4" * 64, evaluation_protocol_sha256="5" * 64)
    assert not report.passes_all_controls
    assert all(row.result is ControlResult.INCONCLUSIVE for row in report.outcomes)
