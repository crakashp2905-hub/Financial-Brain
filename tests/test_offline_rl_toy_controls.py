from __future__ import annotations

import pytest

from financial_brain.learning.offline_rl_toy_controls import (
    ToyControlError,
    seeded_toy_control,
)


def test_seeded_controls_are_reproducible_and_hash_bound():
    left = seeded_toy_control(control="ZERO_ALPHA_RANDOM_WALK", seed=7, observations=100)
    right = seeded_toy_control(control="ZERO_ALPHA_RANDOM_WALK", seed=7, observations=100)
    assert left == right
    assert left.dataset_sha256 == right.dataset_sha256
    assert left.expected_alpha_per_step == 0.0


def test_zero_alpha_random_walk_has_no_signal_information_in_expectation():
    null = seeded_toy_control(control="ZERO_ALPHA_RANDOM_WALK", seed=11,
                              observations=20_000, innovation_std=0.01)
    # Sampling noise is expected; this bound checks the seeded negative control
    # does not accidentally wire signal into outcomes.
    assert abs(null.signal_return_spread) < 0.0005


def test_known_alpha_positive_control_is_detected_above_noise():
    positive = seeded_toy_control(control="KNOWN_ALPHA_SIGNAL", seed=11,
                                  observations=20_000, alpha_per_step=0.001,
                                  innovation_std=0.01)
    assert positive.expected_alpha_per_step == 0.001
    assert positive.signal_return_spread == pytest.approx(0.002, abs=0.0005)


@pytest.mark.parametrize("kwargs", [
    {"control": "UNKNOWN", "seed": 1, "observations": 10},
    {"control": "ZERO_ALPHA_RANDOM_WALK", "seed": -1, "observations": 10},
    {"control": "ZERO_ALPHA_RANDOM_WALK", "seed": 1, "observations": 3},
    {"control": "KNOWN_ALPHA_SIGNAL", "seed": 1, "observations": 10, "alpha_per_step": -0.1},
])
def test_invalid_toy_control_config_fails_closed(kwargs):
    with pytest.raises(ToyControlError):
        seeded_toy_control(**kwargs)
