# Common policy stress matrix v1

Checklist link: `SL-23-11` (`docs/edge-program/Financial_Brain_Unified_Master_Checklist_v3_0.md`).

`financial_brain.learning.stress_comparison` provides a deterministic, fail-closed comparison
contract for four policy families: fixed champion, online bandit, meta learner, and regime router.
Every family must submit a frozen-version exposure for every case in the same hashed matrix. The
scorer rejects missing or duplicate cases, policy-version drift, out-of-universe positions, and
gross exposure beyond a common cap. Net P&L includes the same case-specific round-trip cost for all
families, increased conservatively as the supplied liquidity multiplier falls.

Matrices are explicitly synthetic and record a source description and source-content SHA-256.
Reports are content hashed and expose per-case exposure, costs, net return, and worst-case loss.
The tool does not generate policy decisions, source/calibrate historical stress episodes, model
path-dependent drawdown, provide confidence intervals, or prove live/historical performance.
Therefore this advances the checklist item to **PARTIAL**. It does not register actual policy
implementations or a protected empirical cohort, and cannot be used to promote a policy.

## Remaining work for completion

1. Add frozen adapters from the actual champion, online bandit, meta learner, and regime router.
2. Construct source-reviewed historical or synthetic stress cases with explicit rights and
   independently validated event/availability clocks; keep synthetic and historical cases separate.
3. Replay all adapters across the same chronological shock paths, including spread/depth collapse,
   gaps, exchange halts, missing feeds, and correlated exits; model partial fills and position paths.
4. Freeze policy versions, capital basis, cost model, case weights, and comparison protocol before
   observing outcomes; require a source-hashed prospective or independently reproducible report.
5. Add dependence-aware uncertainty, multiple-comparison control, and explicit no-promotion outcomes.

Verification: `tests/test_stress_comparison.py` checks deterministic hashing, full common-matrix
coverage, cost inclusion, policy pinning, exposure caps, and explicit synthetic labeling.
