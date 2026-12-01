from datetime import date

import pytest

from financial_brain.learning.episodes import (
    EpisodeBoundary,
    EpisodeBoundaryError,
    EpisodeBoundaryPolicy,
    EpisodeCoordinates,
)


def coordinates(**changes) -> EpisodeCoordinates:
    values = {
        "account_id": "paper-1", "account_epoch": "restart-1", "instrument_id": "NSE:INFY",
        "session_id": "session-1", "session_date": date(2026, 11, 28),
        "option_expiry": date(2026, 12, 3),
    }
    values.update(changes)
    return EpisodeCoordinates(**values)


def test_default_episode_identity_covers_instrument_session_month_expiry_and_restart():
    policy = EpisodeBoundaryPolicy("default")
    base = coordinates()
    assert policy.continues(base, coordinates())
    assert EpisodeBoundary.INSTRUMENT in policy.boundary_reasons(base, coordinates(instrument_id="NSE:TCS"))
    assert EpisodeBoundary.SESSION in policy.boundary_reasons(base, coordinates(session_id="session-2"))
    assert EpisodeBoundary.MONTH in policy.boundary_reasons(
        base, coordinates(session_date=date(2026, 12, 1), session_id="session-2"))
    assert EpisodeBoundary.OPTION_EXPIRY in policy.boundary_reasons(
        base, coordinates(option_expiry=date(2026, 12, 10)))
    assert EpisodeBoundary.ACCOUNT_RESTART in policy.boundary_reasons(base, coordinates(account_epoch="restart-2"))


def test_configured_month_boundary_allows_session_continuity_within_month():
    policy = EpisodeBoundaryPolicy("monthly", frozenset({
        EpisodeBoundary.INSTRUMENT, EpisodeBoundary.MONTH, EpisodeBoundary.ACCOUNT_RESTART,
    }))
    previous = coordinates()
    later_session = coordinates(session_id="session-2", session_date=date(2026, 11, 30))
    assert policy.continues(previous, later_session)
    next_month = coordinates(session_id="session-3", session_date=date(2026, 12, 1))
    assert policy.boundary_reasons(previous, next_month) == (EpisodeBoundary.MONTH,)


def test_episode_identity_is_stable_and_never_carries_across_restart_or_account():
    policy = EpisodeBoundaryPolicy("monthly", frozenset({
        EpisodeBoundary.INSTRUMENT, EpisodeBoundary.MONTH, EpisodeBoundary.ACCOUNT_RESTART,
    }))
    base = coordinates()
    assert policy.episode_id(base) == policy.episode_id(coordinates())
    assert policy.episode_id(base) != policy.episode_id(coordinates(account_epoch="restart-2"))
    assert policy.episode_id(base) != policy.episode_id(coordinates(account_id="paper-2"))


@pytest.mark.parametrize("boundaries", [
    frozenset({EpisodeBoundary.SESSION, EpisodeBoundary.ACCOUNT_RESTART}),
    frozenset({EpisodeBoundary.INSTRUMENT, EpisodeBoundary.SESSION}),
])
def test_instrument_and_account_restart_boundaries_cannot_be_disabled(boundaries):
    with pytest.raises(EpisodeBoundaryError, match="mandatory"):
        EpisodeBoundaryPolicy("unsafe", boundaries)
