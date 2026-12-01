from financial_brain.learning.action_support import ActionSupportResult
from financial_brain.learning.q_inference_guard import (
    QInferenceGuardConfig,
    QInferenceGuardError,
    QInferenceRequest,
    guard_offline_q_inference,
)


MANIFEST = "a" * 64


def config(**changes):
    values = {
        "training_manifest_sha256": MANIFEST,
        "observed_option_contract_ids": frozenset({"NIFTY-2026-12-24-25000-CE"}),
        "observed_quote_regimes": frozenset({"NORMAL", "WIDE"}),
        "maximum_training_leverage": 2.0,
        "absolute_maximum_leverage": 3.0,
        "safe_fallback_action": "CASH", "maximum_q_uncertainty": 0.5,
    }
    values.update(changes)
    return QInferenceGuardConfig(**values)


def support(action, *, allowed=True, receipt=None):
    return ActionSupportResult(
        action, 20, 0.5, 0.1 if allowed else 9.0, 0.5 if allowed else 0.5,
        allowed, "WITHIN_CALIBRATED_LOGGED_SUPPORT" if allowed else "STATE_ACTION_OUT_OF_DISTRIBUTION",
        receipt or ("b" if action == "LONG" else "c") * 64,
    )


def request(**changes):
    values = {
        "instrument_type": "CASH_EQUITY", "contract_id": None, "leverage": 1.0,
        "quote_regime": "NORMAL", "feasible_actions": ("CASH", "LONG"),
        "action_support": (support("CASH"), support("LONG")),
        "q_values": {"CASH": 0.0, "LONG": 1.2},
        "q_uncertainty": {"CASH": 0.1, "LONG": 0.2},
    }
    values.update(changes)
    return QInferenceRequest(**values)


def test_q_inference_selects_only_when_all_domain_and_action_support_gates_pass():
    result = guard_offline_q_inference(request(), config=config())
    assert result.authorized is True
    assert result.selected_action == "LONG"
    assert result.q_value == 1.2
    assert result.reason_codes == ()
    assert len(result.receipt_sha256) == 64


def test_unseen_options_extreme_leverage_and_unobserved_quote_regimes_return_cash():
    unseen = guard_offline_q_inference(
        request(instrument_type="OPTIONS", contract_id="BANKNIFTY-UNKNOWN"), config=config(),
    )
    assert unseen.authorized is False
    assert unseen.selected_action == "CASH"
    assert "UNSEEN_OPTION_CONTRACT" in unseen.reason_codes
    high_lev = guard_offline_q_inference(request(leverage=2.1), config=config())
    assert "LEVERAGE_OUTSIDE_TRAINING_SUPPORT" in high_lev.reason_codes
    regime = guard_offline_q_inference(request(quote_regime="GAP_WIDE"), config=config())
    assert "UNOBSERVED_QUOTE_REGIME" in regime.reason_codes
    assert all(result.q_value is None for result in (unseen, high_lev, regime))


def test_any_ood_or_infeasible_q_action_blocks_policy_inference():
    ood = guard_offline_q_inference(
        request(action_support=(support("CASH"), support("LONG", allowed=False))), config=config(),
    )
    assert ood.selected_action == "CASH"
    assert "Q_ACTION_OUTSIDE_LOGGED_STATE_ACTION_SUPPORT" in ood.reason_codes
    infeasible = guard_offline_q_inference(
        request(q_values={"CASH": 0.0, "SHORT": 99.0}), config=config(),
    )
    assert infeasible.selected_action == "CASH"
    assert "INVALID_OR_INFEASIBLE_Q_ACTION" in infeasible.reason_codes


def test_fallback_must_be_feasible_and_training_leverage_cap_is_bounded():
    try:
        guard_offline_q_inference(request(feasible_actions=("LONG",)), config=config())
    except QInferenceGuardError as exc:
        assert "fallback action" in str(exc)
    else:
        raise AssertionError("unsafe inference should not proceed without a safe fallback")
    try:
        config(maximum_training_leverage=4.0)
    except QInferenceGuardError as exc:
        assert "absolute inference cap" in str(exc)
    else:
        raise AssertionError("training leverage must respect the absolute configured cap")



def test_uncertain_q_values_fall_back_to_cash_without_disclosing_a_q_value():
    result = guard_offline_q_inference(
        request(q_uncertainty={"CASH": 0.1, "LONG": 0.6}), config=config(),
    )
    assert result.authorized is False
    assert result.selected_action == "CASH"
    assert result.q_value is None
    assert "Q_UNCERTAINTY_ABOVE_LIMIT" in result.reason_codes
