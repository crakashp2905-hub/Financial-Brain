"""Typed provenance contracts separating replay, synthetic stress and observed paper runs."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum


class SimulationModeError(ValueError):
    """Simulation run metadata attempts to mix incompatible evidence modes."""


class SimulationMode(StrEnum):
    HISTORICAL_REPLAY = "HISTORICAL_REPLAY"
    SYNTHETIC_STRESS = "SYNTHETIC_STRESS"
    PROSPECTIVE_PAPER = "PROSPECTIVE_PAPER"


_SHA = re.compile(r"^[0-9a-f]{64}$")


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SimulationModeError(f"{field} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class SimulationRunEvidence:
    """Evidence label for one run; synthetic seeds are represented only by commitments."""

    run_id: str
    mode: SimulationMode
    simulator_version_sha256: str
    source_id: str
    source_sha256: str
    event_count: int
    started_at_utc: datetime
    last_event_available_at_utc: datetime
    scenario_sha256: str | None = None
    seed_commitment_sha256: str | None = None
    prospective_session_id: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id.strip() or not self.source_id.strip():
            raise SimulationModeError("run and source identities are required")
        if not isinstance(self.mode, SimulationMode):
            raise SimulationModeError("simulation mode must use a closed enum")
        for name in ("simulator_version_sha256", "source_sha256"):
            if not _SHA.fullmatch(getattr(self, name)):
                raise SimulationModeError(f"{name} must be lowercase SHA-256")
        if type(self.event_count) is not int or self.event_count < 1:
            raise SimulationModeError("simulation evidence must include at least one event")
        started = _aware(self.started_at_utc, "started_at_utc")
        available = _aware(self.last_event_available_at_utc, "last_event_available_at_utc")
        if available < started:
            raise SimulationModeError("last event availability cannot precede run start")
        object.__setattr__(self, "started_at_utc", started)
        object.__setattr__(self, "last_event_available_at_utc", available)
        for name in ("scenario_sha256", "seed_commitment_sha256"):
            value = getattr(self, name)
            if value is not None and not _SHA.fullmatch(value):
                raise SimulationModeError(f"{name} must be lowercase SHA-256")
        if self.mode is SimulationMode.HISTORICAL_REPLAY:
            if self.scenario_sha256 or self.seed_commitment_sha256 or self.prospective_session_id:
                raise SimulationModeError("historical replay cannot claim synthetic seed or prospective session")
        elif self.mode is SimulationMode.SYNTHETIC_STRESS:
            if not self.scenario_sha256 or not self.seed_commitment_sha256 or self.prospective_session_id:
                raise SimulationModeError("synthetic stress requires scenario and hidden-seed commitments only")
            if self.source_id != "SYNTHETIC_STRESS_SCENARIO":
                raise SimulationModeError("synthetic stress must use its distinct source label")
        elif self.mode is SimulationMode.PROSPECTIVE_PAPER:
            if not self.prospective_session_id or self.scenario_sha256 or self.seed_commitment_sha256:
                raise SimulationModeError("prospective paper requires a session identity and observed source only")
            if self.source_id != "KITE_CONNECT_READ_ONLY":
                raise SimulationModeError("prospective paper requires the observed Kite source label")

    @property
    def evidence_sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"),
                               allow_nan=False).encode()).hexdigest()

    def as_dict(self) -> dict[str, object]:
        """Serialize the seed commitment, never the seed value or RNG state."""
        return {
            "schema": "fb.learning_simulation_evidence.v1", "run_id": self.run_id,
            "mode": self.mode.value, "simulator_version_sha256": self.simulator_version_sha256,
            "source_id": self.source_id, "source_sha256": self.source_sha256,
            "event_count": self.event_count, "started_at_utc": self.started_at_utc.isoformat(),
            "last_event_available_at_utc": self.last_event_available_at_utc.isoformat(),
            "scenario_sha256": self.scenario_sha256,
            "seed_commitment_sha256": self.seed_commitment_sha256,
            "prospective_session_id": self.prospective_session_id,
            "independent_attestation": False,
        }


__all__ = ["SimulationMode", "SimulationModeError", "SimulationRunEvidence"]
