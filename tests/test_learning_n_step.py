import pytest

from financial_brain.learning.n_step import (
    EconomicStep,
    NStepError,
    TerminationReason,
    build_n_step_target,
)


def step(index, *, state=None, action="A", reward=0.0, fees=0.0, next_state=None,
         outstanding=0.0, termination=TerminationReason.CONTINUE,
         liquidation=None, liquidation_fees=None, settled=True):
    if termination is not TerminationReason.CONTINUE:
        next_state = None
    elif next_state is None:
        next_state = f"s{index + 1}"
    return EconomicStep("episode", index, state or f"s{index}", action, reward, fees,
                        next_state, outstanding, termination, liquidation,
                        liquidation_fees, settled, f"{index + 1:064x}")


def test_n_step_target_compounds_net_rewards_and_bootstraps_only_after_full_horizon():
    rows = (step(0, reward=1.0, fees=0.1), step(1, reward=2.0, fees=0.2))
    target = build_n_step_target(rows, horizon=2, gamma=0.5, bootstrap_value=4.0)
    assert target.target == pytest.approx(2.8)
    assert target.steps_used == 2
    assert target.terminal is False
    assert target.gross_rewards == pytest.approx(2.0)
    assert target.fees == pytest.approx(0.2)
    assert target.bootstrap_value == 4.0
    assert len(target.evidence_sha256) == 64


def test_session_and_contract_boundaries_stop_bootstrap_and_resolve_open_positions():
    rows = (
        step(0, reward=1.0, fees=0.1),
        step(1, reward=2.0, fees=0.2),
        step(2, reward=0.5, fees=0.05, outstanding=1.0,
             termination=TerminationReason.CONTRACT_SETTLEMENT,
             liquidation=3.0, liquidation_fees=0.3),
    )
    target = build_n_step_target(rows, horizon=3, gamma=0.5)
    assert target.target == pytest.approx(2.5875)
    assert target.terminal is True
    assert target.steps_used == 3
    assert target.bootstrap_value == 0
    assert target.liquidation_gross_pnl == pytest.approx(0.75)
    assert target.liquidation_fees == pytest.approx(0.075)


def test_early_session_close_stops_shorter_than_requested_horizon():
    rows = (
        step(0, reward=1.0, fees=0.1),
        step(1, reward=-0.5, fees=0.05, termination=TerminationReason.SESSION_CLOSE),
    )
    target = build_n_step_target(rows, horizon=4, gamma=0.9)
    assert target.target == pytest.approx(0.405)
    assert target.steps_used == 2
    assert target.terminal is True


def test_unresolved_outstanding_position_never_gets_terminal_reward_or_bootstrap():
    with pytest.raises(NStepError, match="settlement is unresolved"):
        step(0, outstanding=2.0, termination=TerminationReason.SESSION_CLOSE,
             settled=False)
    with pytest.raises(NStepError, match="liquidation mark"):
        step(0, outstanding=-1.0, termination=TerminationReason.CONTRACT_SETTLEMENT)
    terminal = step(0, outstanding=1.0, termination=TerminationReason.SESSION_CLOSE,
                    liquidation=1.0, liquidation_fees=0.1)
    with pytest.raises(NStepError, match="cannot bootstrap"):
        build_n_step_target((terminal,), horizon=3, gamma=0.9, bootstrap_value=10.0)


def test_n_step_fails_on_sequence_gap_episode_mix_or_crossing_boundary():
    with pytest.raises(NStepError, match="contiguous"):
        build_n_step_target((step(0), step(2, state="s1")), horizon=2,
                            gamma=0.9, bootstrap_value=1.0)
    mixed = (step(0), EconomicStep("other", 1, "s1", "A", 0.0, 0.0, "s2", 0.0,
                                   TerminationReason.CONTINUE, source_sha256="b" * 64))
    with pytest.raises(NStepError, match="mix episodes"):
        build_n_step_target(mixed, horizon=2, gamma=0.9, bootstrap_value=1.0)
    terminal_then_more = (step(0, termination=TerminationReason.EPISODE_END),
                          step(1, state="s1"))
    with pytest.raises(NStepError, match="contiguous"):
        build_n_step_target(terminal_then_more, horizon=2, gamma=0.9)


@pytest.mark.parametrize("gamma", [-0.1, 1.1, float("nan")])
def test_invalid_gamma_rejected(gamma):
    with pytest.raises(NStepError, match="gamma"):
        build_n_step_target((step(0, termination=TerminationReason.EPISODE_END),),
                            horizon=1, gamma=gamma)

