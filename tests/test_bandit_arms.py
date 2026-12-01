import pytest

from financial_brain.learning.bandit_arms import (
    ArmEligibility, BanditArmError, BanditArmRegistry, CORE_ARM_IDS,
)


def registry(core_eligible=(), external=()):
    core = tuple(ArmEligibility(
        arm_id, arm_id == "CASH" or arm_id in core_eligible,
        "CASH_ALWAYS_AVAILABLE" if arm_id == "CASH" else
        "REGISTERED_AND_ELIGIBLE" if arm_id in core_eligible else "NOT_FORWARD_ELIGIBLE",
        None if arm_id == "CASH" else "a" * 64 if arm_id in core_eligible else None,
    ) for arm_id in CORE_ARM_IDS)
    return BanditArmRegistry(core, tuple(external))


def test_cash_is_always_available_and_historical_candidates_are_not_forced():
    arms = registry()
    assert arms.available_arm_ids == ("CASH",)
    assert set(arms.eligibility_reasons) == set(CORE_ARM_IDS)
    assert arms.eligibility_reasons["H005"] == "NOT_FORWARD_ELIGIBLE"


def test_core_and_external_desks_are_available_only_with_receipt_backed_eligibility():
    arms = registry(
        core_eligible={"H003"},
        external=(
            ArmEligibility("EXTERNAL:OPTIONS", True, "DESK_APPROVED", "b" * 64),
            ArmEligibility("EXTERNAL:MF", False, "NO_INTRADAY_ELIGIBILITY"),
        ),
    )
    assert arms.available_arm_ids == ("CASH", "EXTERNAL:OPTIONS", "H003")
    assert len(arms.registry_sha256) == 64


def test_registry_requires_exact_core_catalog_and_receipt_for_eligible_trading_arms():
    with pytest.raises(BanditArmError, match="core arm registry"):
        BanditArmRegistry((ArmEligibility("CASH", True, "CASH"),))
    with pytest.raises(BanditArmError, match="eligibility receipt"):
        ArmEligibility("H005", True, "HISTORICAL_ONLY")
    with pytest.raises(BanditArmError, match="EXTERNAL"):
        registry(external=(ArmEligibility("OPTIONS", True, "APPROVED", "b" * 64),))
