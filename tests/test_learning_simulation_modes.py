from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.learning.simulation_modes import (
    SimulationMode,
    SimulationModeError,
    SimulationRunEvidence,
)


START = datetime(2026, 11, 27, 4, tzinfo=timezone.utc)
HASH = "a" * 64


def base(**changes):
    values = {
        "run_id": "run-1", "mode": SimulationMode.HISTORICAL_REPLAY,
        "simulator_version_sha256": HASH, "source_id": "KITE_HISTORICAL_ARCHIVE",
        "source_sha256": "b" * 64, "event_count": 20, "started_at_utc": START,
        "last_event_available_at_utc": START + timedelta(minutes=5),
    }
    values.update(changes)
    return SimulationRunEvidence(**values)


def test_three_execution_evidence_modes_are_explicit_and_hash_distinct():
    replay = base()
    stress = base(mode=SimulationMode.SYNTHETIC_STRESS,
                  source_id="SYNTHETIC_STRESS_SCENARIO", source_sha256="c" * 64,
                  scenario_sha256="d" * 64, seed_commitment_sha256="e" * 64)
    paper = base(mode=SimulationMode.PROSPECTIVE_PAPER,
                 source_id="KITE_CONNECT_READ_ONLY", source_sha256="f" * 64,
                 prospective_session_id="nse-session-2026-11-27")
    assert {replay.as_dict()["mode"], stress.as_dict()["mode"], paper.as_dict()["mode"]} == {
        "HISTORICAL_REPLAY", "SYNTHETIC_STRESS", "PROSPECTIVE_PAPER"}
    assert len({replay.evidence_sha256, stress.evidence_sha256, paper.evidence_sha256}) == 3
    keys = json_keys(stress.as_dict())
    assert "random_seed" not in keys and "rng_state" not in keys
    assert stress.as_dict()["seed_commitment_sha256"] == "e" * 64
    assert stress.as_dict()["independent_attestation"] is False


def json_keys(value):
    return " ".join(str(key) for key in value)


@pytest.mark.parametrize("changes,match", [
    ({"mode": SimulationMode.SYNTHETIC_STRESS,
      "source_id": "SYNTHETIC_STRESS_SCENARIO", "scenario_sha256": "d" * 64}, "hidden-seed commitments"),
    ({"mode": SimulationMode.PROSPECTIVE_PAPER,
      "source_id": "KITE_CONNECT_READ_ONLY"}, "session identity"),
    ({"mode": SimulationMode.PROSPECTIVE_PAPER,
      "source_id": "SYNTHETIC_STRESS_SCENARIO", "prospective_session_id": "session"}, "Kite source label"),
    ({"last_event_available_at_utc": START - timedelta(seconds=1)}, "cannot precede run start"),
])
def test_mode_contract_rejects_mixed_or_inconsistent_evidence(changes, match):
    with pytest.raises(SimulationModeError, match=match):
        base(**changes)
