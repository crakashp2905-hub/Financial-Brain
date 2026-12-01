"""In-process simulator snapshots with opaque random-state checkpoints for replay."""
from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any


class SimulatorSnapshotError(ValueError):
    """Snapshot identity or replay state is invalid."""


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise SimulatorSnapshotError("snapshot state must contain only finite numbers")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise SimulatorSnapshotError(f"unsupported simulator snapshot value {type(value).__name__}")


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class SimulatorSnapshot:
    snapshot_id: str
    run_id: str
    event_cursor: int
    state: Mapping[str, Any]
    state_sha256: str
    random_state_commitment_sha256: str
    snapshot_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {"schema": "fb.simulator_snapshot.v1", "snapshot_id": self.snapshot_id,
                "run_id": self.run_id, "event_cursor": self.event_cursor,
                "state": _thaw(self.state), "state_sha256": self.state_sha256,
                "random_state_commitment_sha256": self.random_state_commitment_sha256,
                "snapshot_sha256": self.snapshot_sha256}


class SimulatorReplayState:
    """Own policy-inaccessible RNG state and checkpoint it behind opaque snapshot IDs.

    This is a same-process encapsulation boundary, not a hostile-code security sandbox.
    A production runner must isolate the policy from this object and persist checkpoints.
    """

    def __init__(self, *, run_id: str, seed: int | str | bytes) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise SimulatorSnapshotError("run_id is required")
        self._run_id = run_id
        self._rng = random.Random(seed)
        self._checkpoints: dict[str, tuple[tuple[Any, ...], dict[str, Any], int]] = {}

    def draw_uniform(self) -> float:
        """Return one scenario draw; never return the seed or generator state."""
        return self._rng.random()

    def capture(self, *, event_cursor: int, state: Mapping[str, Any]) -> SimulatorSnapshot:
        if type(event_cursor) is not int or event_cursor < 0:
            raise SimulatorSnapshotError("event_cursor must be a nonnegative integer")
        if not isinstance(state, Mapping) or not state:
            raise SimulatorSnapshotError("simulator state must be a nonempty object")
        canonical_state = _canonical(state)
        state_raw = json.dumps(canonical_state, sort_keys=True, separators=(",", ":"), allow_nan=False)
        state_hash = hashlib.sha256(state_raw.encode()).hexdigest()
        rng_state = self._rng.getstate()
        rng_raw = repr(rng_state).encode()
        rng_hash = hashlib.sha256(rng_raw).hexdigest()
        body = {"run_id": self._run_id, "event_cursor": event_cursor,
                "state_sha256": state_hash, "random_state_commitment_sha256": rng_hash}
        snapshot_id = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        snapshot_body = {"snapshot_id": snapshot_id, **body}
        snapshot_hash = hashlib.sha256(json.dumps(
            snapshot_body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self._checkpoints[snapshot_id] = (rng_state, canonical_state, event_cursor)
        return SimulatorSnapshot(snapshot_id, self._run_id, event_cursor, _freeze(canonical_state),
                                 state_hash, rng_hash, snapshot_hash)

    def rewind(self, snapshot: SimulatorSnapshot) -> dict[str, Any]:
        """Restore an owned checkpoint and return only the historical simulator state."""
        if not isinstance(snapshot, SimulatorSnapshot) or snapshot.run_id != self._run_id:
            raise SimulatorSnapshotError("snapshot belongs to another simulator run")
        saved = self._checkpoints.get(snapshot.snapshot_id)
        if saved is None:
            raise SimulatorSnapshotError("snapshot checkpoint is unavailable")
        rng_state, state, cursor = saved
        state_raw = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False)
        state_hash = hashlib.sha256(state_raw.encode()).hexdigest()
        rng_hash = hashlib.sha256(repr(rng_state).encode()).hexdigest()
        body = {"run_id": self._run_id, "event_cursor": cursor,
                "state_sha256": state_hash, "random_state_commitment_sha256": rng_hash}
        snapshot_id = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        snapshot_body = {"snapshot_id": snapshot_id, **body}
        expected_hash = hashlib.sha256(json.dumps(
            snapshot_body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if (cursor != snapshot.event_cursor or state_hash != snapshot.state_sha256
                or rng_hash != snapshot.random_state_commitment_sha256
                or snapshot_id != snapshot.snapshot_id or expected_hash != snapshot.snapshot_sha256):
            raise SimulatorSnapshotError("snapshot metadata does not match the private checkpoint")
        self._rng.setstate(rng_state)
        return _thaw(_freeze(state))


__all__ = ["SimulatorReplayState", "SimulatorSnapshot", "SimulatorSnapshotError"]
