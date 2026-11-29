# Seed registers and reproducibility reports v1

The agent API declares two modes:

- `DETERMINISTIC_SIMULATION` records a named simulation seed and requires deterministic kernels. Its report is reproducible only when at least two replays with that seed produce identical output and metric hashes; drift is returned as `reproducible: false`.
- `PROBABILISTIC_TRAINING` requires at least two distinct, named training-replica seeds and records one evidence row per registered replicate. Each run is tied to the same data-contract, protocol, code, and environment hashes.

`SeedRegister.sha256` commits the complete mode and seed assignment. `ReproducibilityReport.machine_record()` emits the register digest, all per-run output/metric digests, and the mode-specific reproducibility result.

## Integration limitation

These types validate and report declared seeds but do not set framework RNGs or force existing simulation/training functions to consume the register. Each experiment executor still needs to apply the seeds and emit this report from actual runs.
