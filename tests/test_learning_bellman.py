import pytest

from financial_brain.learning.bellman import (
    BellmanError, FQETransition, Transition, conservative_q_values,
    fitted_q_evaluation, fitted_q_iteration, target,
)


def test_two_step_hand_computed_bellman_backup_and_terminal_value():
    terminal = Transition("s1", "EXIT", 2.0, None, True)
    first = Transition("s0", "ENTER", 1.0, "s1", False)
    q = fitted_q_iteration((first, terminal), gamma=0.5, iterations=2)
    assert q[("s1", "EXIT")] == 2.0
    assert q[("s0", "ENTER")] == 2.0
    assert target(terminal, q, gamma=0.5) == 2.0  # no terminal bootstrap


def test_three_step_fixture_uses_logged_action_support_and_deterministic_updates():
    rows = (
        Transition("s2", "CASH", 3.0, None, True),
        Transition("s1", "HOLD", 2.0, "s2", False),
        Transition("s0", "ENTER", 1.0, "s1", False),
        Transition("s1", "CASH", 0.0, "s2", False),
    )
    q = fitted_q_iteration(rows, gamma=0.5, iterations=3)
    assert q == fitted_q_iteration(rows, gamma=0.5, iterations=3)
    assert q[("s2", "CASH")] == 3.0
    assert q[("s1", "HOLD")] == 3.5
    assert q[("s0", "ENTER")] == 2.75
    assert ("s0", "CASH") not in q  # no unseen action value is generated


def test_terminal_state_and_missing_support_are_rejected_or_do_not_bootstrap():
    with pytest.raises(BellmanError, match="cannot bootstrap"):
        Transition("s", "a", 1.0, "next", True)
    row = Transition("s", "a", 1.0, "next", False)
    with pytest.raises(BellmanError, match="no supported action"):
        target(row, {}, gamma=0.9)


@pytest.mark.parametrize("gamma", [-0.1, 1.1, float("nan")])
def test_invalid_discount_is_rejected(gamma):
    with pytest.raises(BellmanError, match="gamma"):
        target(Transition("s", "a", 1.0, None, True), {}, gamma=gamma)


def test_conservative_screen_demotes_unsupported_actions_without_changing_logged_values():
    q = {("s", "CASH"): 0.1, ("s", "LONG"): 0.2, ("s", "SHORT"): 100.0}
    conservative = conservative_q_values(q, supported_actions={"s": frozenset({"CASH", "LONG"})},
                                         penalty=1000.0)
    assert conservative[("s", "CASH")] == q[("s", "CASH")]
    assert conservative[("s", "LONG")] == q[("s", "LONG")]
    assert conservative[("s", "SHORT")] == -900.0
    assert max((a for (state, a), _ in conservative.items() if state == "s"),
               key=lambda action: conservative[("s", action)]) == "LONG"


def test_conservative_penalty_must_be_finite_and_non_negative():
    with pytest.raises(BellmanError, match="penalty"):
        conservative_q_values({("s", "a"): 1.0}, supported_actions={}, penalty=-1.0)


def test_fitted_q_evaluation_follows_fixed_policy_instead_of_maximizing_actions():
    s0, s1 = (0, 1), (1, 0)
    rows = (
        FQETransition(s0, "ENTER", 1.0, s1, False),
        FQETransition(s1, "HOLD", 2.0, None, True),
        FQETransition(s1, "ALTERNATIVE", 100.0, None, True),
    )
    values = fitted_q_evaluation(
        rows, policy={s0: "ENTER", s1: "HOLD"}, gamma=0.5, iterations=3,
    )
    assert values[(s1, "HOLD")] == 2.0
    assert values[(s1, "ALTERNATIVE")] == 100.0
    assert values[(s0, "ENTER")] == 2.0  # 1 + 0.5 * policy's HOLD value


def test_fitted_q_evaluation_fails_closed_when_policy_action_is_unobserved():
    s0, s1 = (0,), (1,)
    rows = (FQETransition(s0, "ENTER", 1.0, s1, False),
            FQETransition(s1, "HOLD", 0.0, None, True))
    with pytest.raises(BellmanError, match="outside logged support"):
        fitted_q_evaluation(rows, policy={s0: "ENTER", s1: "SELL"}, gamma=0.9)


def test_fqe_transition_requires_compact_consistent_discrete_states():
    with pytest.raises(BellmanError, match="1..8"):
        FQETransition((), "HOLD", 0.0, None, True)
    with pytest.raises(BellmanError, match="same-width"):
        FQETransition((0, 1), "HOLD", 0.0, (1,), False)
