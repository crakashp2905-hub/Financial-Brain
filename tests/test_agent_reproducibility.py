from dataclasses import replace

import pytest

from financial_brain.agents.reproducibility import (
    ReproducibilityError,
    ReproducibilityReport,
    SeedAssignment,
    SeedRegister,
    SeedRunEvidence,
)

H = "a" * 64


def register(mode="DETERMINISTIC_SIMULATION", assignments=None):
    if assignments is None:
        assignments = (SeedAssignment("simulation", 17),)
    return SeedRegister("run-1", mode, assignments, H, "b" * 64, "c" * 64, "d" * 64, True)


def evidence(component="simulation", seed=17, output=H, metrics="e" * 64, replay=0):
    return SeedRunEvidence(component, seed, output, metrics, replay)


def test_deterministic_simulation_reports_matching_replays_and_pins_manifest_hashes():
    seeds = register()
    report = ReproducibilityReport(seeds, (evidence(replay=0), evidence(replay=1)))
    body = report.machine_record()
    assert report.reproducible
    assert body["schema_id"] == "fb.reproducibility-report.v1"
    assert body["seed_register_sha256"] == seeds.sha256
    assert body["mode"] == "DETERMINISTIC_SIMULATION"


def test_deterministic_simulation_exposes_nonreproducible_output_drift():
    report = ReproducibilityReport(register(), (evidence(replay=0), evidence(output="f" * 64, replay=1)))
    assert not report.reproducible
    assert report.machine_record()["reproducible"] is False


def test_probabilistic_training_requires_distinct_registered_replicates_and_reports_coverage():
    assignments = (SeedAssignment("training_replica_1", 11),
                   SeedAssignment("training_replica_2", 29))
    seeds = register("PROBABILISTIC_TRAINING", assignments)
    report = ReproducibilityReport(seeds, (
        evidence("training_replica_1", 11, H, "e" * 64),
        evidence("training_replica_2", 29, "f" * 64, "1" * 64),
    ))
    assert report.reproducible
    assert len(report.machine_record()["run_evidence"]) == 2


@pytest.mark.parametrize("assignments", [
    (), (SeedAssignment("training_replica_1", 5),),
    (SeedAssignment("training_replica_1", 5), SeedAssignment("training_replica_2", 5)),
])
def test_probabilistic_training_requires_two_distinct_seed_values(assignments):
    with pytest.raises(ReproducibilityError, match="seed register|two distinct"):
        register("PROBABILISTIC_TRAINING", assignments)


def test_register_rejects_unregistered_evidence_and_incomplete_training_report():
    seeds = register()
    with pytest.raises(ReproducibilityError, match="unregistered seed"):
        ReproducibilityReport(seeds, (evidence("simulation", 18),))
    training = register("PROBABILISTIC_TRAINING", (
        SeedAssignment("training_replica_1", 11), SeedAssignment("training_replica_2", 29)))
    with pytest.raises(ReproducibilityError, match="cover every registered"):
        ReproducibilityReport(training, (evidence("training_replica_1", 11),))


def test_seed_or_environment_change_changes_register_digest():
    first = register()
    changed = replace(first, assignments=(SeedAssignment("simulation", 18),))
    other_env = replace(first, environment_sha256="e" * 64)
    assert first.sha256 != changed.sha256
    assert first.sha256 != other_env.sha256
