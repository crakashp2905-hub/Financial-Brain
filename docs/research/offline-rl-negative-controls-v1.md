# Offline-RL negative controls v1

`build_offline_rl_control_suite` creates deterministic, seeded control data for
random labels, random actions, and a zero-alpha return process. The zero-alpha
returns are paired antithetic values with exactly zero aggregate mean. Fixture
rows and the suite are SHA-256 bound and reproducible for a fixed seed.

`assess_offline_rl_admission` rejects a candidate when its declared improvement
is non-positive, either random control matches or exceeds it, or the zero-alpha
fixture creates lift outside the frozen tolerance. It records explicit rejection
reasons and a deterministic report digest. This helper does not itself train an
algorithm or derive the supplied improvement statistics; those must come from
the same frozen evaluation pipeline for candidate and controls.

The fixtures are synthetic regression controls, not market data, and passing
them does not establish an edge. The gate is not yet wired into every offline-RL
trainer or shared champion-admission pipeline. Algorithm admission remains
blocked until that integration and real prospective evidence exist.
