from dataclasses import replace

import pytest

from financial_brain.learning.simulator_snapshots import (
    SimulatorReplayState,
    SimulatorSnapshotError,
)


def test_snapshot_rewind_restores_state_and_random_stream_without_exposing_seed():
    simulator = SimulatorReplayState(run_id="replay-1", seed=123456)
    simulator.draw_uniform()
    snapshot = simulator.capture(event_cursor=12, state={"cash_inr": "100000", "positions": {"NSE:INFY": 10}})
    expected = simulator.draw_uniform()
    restored = simulator.rewind(snapshot)
    assert restored == {"cash_inr": "100000", "positions": {"NSE:INFY": 10}}
    assert simulator.draw_uniform() == expected
    public = snapshot.as_dict()
    assert public["event_cursor"] == 12
    assert "seed" not in public and "rng_state" not in public
    assert "random_state_commitment_sha256" in public
    with pytest.raises(TypeError):
        snapshot.state["cash_inr"] = "0"


def test_snapshot_rewind_rejects_forgery_and_cross_run_restore():
    first = SimulatorReplayState(run_id="run-a", seed=1)
    other = SimulatorReplayState(run_id="run-b", seed=1)
    snapshot = first.capture(event_cursor=1, state={"cash": "10"})
    with pytest.raises(SimulatorSnapshotError, match="another simulator run"):
        other.rewind(snapshot)
    with pytest.raises(SimulatorSnapshotError, match="metadata does not match"):
        first.rewind(replace(snapshot, event_cursor=2))


def test_snapshot_cannot_capture_invalid_or_unserializable_state():
    simulator = SimulatorReplayState(run_id="run-c", seed=1)
    with pytest.raises(SimulatorSnapshotError, match="nonempty object"):
        simulator.capture(event_cursor=1, state={})
    with pytest.raises(SimulatorSnapshotError, match="finite numbers"):
        simulator.capture(event_cursor=1, state={"future": float("nan")})
    with pytest.raises(SimulatorSnapshotError, match="event_cursor"):
        simulator.capture(event_cursor=-1, state={"cash": "10"})
