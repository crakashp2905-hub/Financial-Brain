import json

import pytest

from financial_brain.learning.target_q import QReplayStep, TabularTargetQ, TargetQConfig, TargetQError


def row(sequence, *, state=None, action="A", reward=1.0, next_state=None,
        next_actions=(), terminal=False, seed=None):
    state = state or f"s{sequence}"
    return QReplayStep("episode-1", sequence, state, action, reward,
                       next_state, next_actions, terminal,
                       f"{seed or sequence + 1:064x}")


def test_terminal_update_has_no_bootstrap_and_huber_gradient_is_bounded():
    config = TargetQConfig(gamma=0.9, learning_rate=0.1, huber_delta=2.0,
                           polyak_tau=0.5, max_abs_reward=1e9)
    trainer = TabularTargetQ(config, online={("s0", "A"): 10.0}, target={})
    update = trainer.update_sequence((row(0, state="s0", reward=-1e8, terminal=True),))[0]
    assert update.target == -1e8
    assert update.td_error == pytest.approx(100000010.0)
    assert update.huber_loss > 0
    assert update.q_after == pytest.approx(9.8)
    assert trainer.target[("s0", "A")] == pytest.approx(4.9)


def test_bellman_target_uses_only_explicit_eligible_next_actions():
    config = TargetQConfig(gamma=0.5, learning_rate=0.1, polyak_tau=0.5)
    trainer = TabularTargetQ(config,
                             online={("s0", "A"): 0.0},
                             target={("s1", "A"): 2.0, ("s1", "B"): 100.0})
    update = trainer.update_sequence((row(0, reward=1.0, next_state="s1",
                                          next_actions=("A",)),))[0]
    assert update.target == pytest.approx(2.0)
    assert update.q_after == pytest.approx(0.1)


def test_missing_supported_target_value_and_bad_sequence_fail_closed():
    trainer = TabularTargetQ(TargetQConfig(), target={("s1", "A"): 1.0})
    with pytest.raises(TargetQError, match="missing for eligible"):
        trainer.update_sequence((row(0, next_state="s1", next_actions=("A", "B")),))
    with pytest.raises(TargetQError, match="contiguous"):
        trainer.update_sequence((row(1, state="s0", next_state="s1", next_actions=("A",)),
                                 row(3, state="s1", terminal=True)))
    with pytest.raises(TargetQError, match="link contiguously"):
        trainer.update_sequence((row(0, next_state="other", next_actions=("A",)),
                                 row(1, state="s1", terminal=True)))


def test_json_checkpoint_roundtrip_is_deterministic_and_config_bound():
    config = TargetQConfig(polyak_tau=0.25, target_update_interval=2)
    trainer = TabularTargetQ(config, online={("s", "A"): 0.75}, target={("s", "A"): 0.5},
                             step_count=8)
    payload = trainer.checkpoint()
    restored = TabularTargetQ.load_checkpoint(payload, config=config)
    assert restored.online == trainer.online
    assert restored.target == trainer.target
    assert restored.step_count == 8
    assert restored.checkpoint() == payload
    with pytest.raises(TargetQError, match="config hash"):
        TabularTargetQ.load_checkpoint(payload, config=TargetQConfig(gamma=0.5))


def test_checkpoint_tampering_duplicates_and_nonfinite_values_are_rejected():
    trainer = TabularTargetQ(TargetQConfig(), online={("s", "A"): 1.0})
    envelope = json.loads(trainer.checkpoint())
    envelope["payload"]["online"][0][2] = 2.0
    with pytest.raises(TargetQError, match="hash mismatch"):
        TabularTargetQ.load_checkpoint(json.dumps(envelope).encode())
    with pytest.raises(TargetQError, match="finite"):
        TabularTargetQ(TargetQConfig(), online={("s", "A"): float("inf")})

