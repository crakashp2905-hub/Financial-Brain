from __future__ import annotations

import pytest

from financial_brain.learning.episode_terminal import (
    EpisodeBoundaryInput,
    EpisodeTerminalError,
    TerminalReason,
    resolve_episode_boundary,
    terminal_episode_return_target,
)


def test_ruin_is_terminal_includes_full_loss_and_disallows_bootstrap():
    result = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100_000, ending_equity_after_costs=0,
    ))
    assert result.reason is TerminalReason.RUIN
    assert result.terminal and not result.truncated and not result.bootstrap_allowed
    assert result.net_episode_return == -1.0
    assert result.lost_equity_fraction == 1.0


def test_forced_liquidation_is_terminal_with_after_cost_equity_outcome():
    result = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100_000, ending_equity_after_costs=72_500, forced_liquidation=True,
    ))
    assert result.reason is TerminalReason.FORCED_LIQUIDATION
    assert result.terminal and not result.bootstrap_allowed
    assert result.net_episode_return == pytest.approx(-0.275)
    assert result.lost_equity_fraction == pytest.approx(0.275)


def test_missing_data_is_visible_truncation_and_does_not_bootstrap():
    result = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100_000, ending_equity_after_costs=90_000, missing_data=True,
    ))
    assert result.reason is TerminalReason.MISSING_DATA_TRUNCATION
    assert not result.terminal and result.truncated and not result.bootstrap_allowed
    assert result.lost_equity_fraction == pytest.approx(0.1)


def test_scheduled_end_and_continuing_episode_boundaries_are_distinct():
    scheduled = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100, ending_equity_after_costs=102, scheduled_end=True,
    ))
    continuing = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100, ending_equity_after_costs=102,
    ))
    assert scheduled.reason is TerminalReason.SCHEDULED_END and scheduled.terminal
    assert continuing.reason is TerminalReason.CONTINUES and continuing.bootstrap_allowed
    assert terminal_episode_return_target(scheduled) == pytest.approx(.02)
    with pytest.raises(EpisodeTerminalError, match="fully observed terminal"):
        terminal_episode_return_target(continuing)


def test_missing_data_truncation_cannot_become_a_terminal_training_target():
    truncated = resolve_episode_boundary(EpisodeBoundaryInput(
        starting_equity=100, ending_equity_after_costs=90, missing_data=True,
    ))
    with pytest.raises(EpisodeTerminalError, match="fully observed terminal"):
        terminal_episode_return_target(truncated)


def test_conflicting_boundary_and_invalid_financial_values_fail_closed():
    with pytest.raises(EpisodeTerminalError, match="missing outcome"):
        resolve_episode_boundary(EpisodeBoundaryInput(100, 0, forced_liquidation=True, missing_data=True))
    with pytest.raises(EpisodeTerminalError, match="finite"):
        resolve_episode_boundary(EpisodeBoundaryInput(100, float("nan")))
    with pytest.raises(EpisodeTerminalError, match="positive"):
        resolve_episode_boundary(EpisodeBoundaryInput(0, 0))
