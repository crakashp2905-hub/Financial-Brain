# Learning behavior dataset adequacy

**Scope:** repository source and checked-in artifacts on 2026-11-29. This is an evidence
classification, not a claim that local files outside the repository were inspected or that any
model is profitable.

## Decision rule

Use each dataset only for the strongest task whose required evidence it actually contains.
Forecast labels and observed actions are different targets. A historical action without a logged
behavior probability can describe what happened, but cannot support propensity-based evaluation
of an alternative policy. A replayed fill remains hypothetical. An in-memory policy receipt is not
a durable training dataset.

| Dataset class present or defined in the repository | Contextual bandit | Supervised predictor | Offline RL / sequential OPE | Current decision |
| --- | --- | --- | --- | --- |
| Point-in-time, corporate-action-aware NSE equity bars and the chronological, embargoed forecast dataset contract in `forecasting/dataset.py` | **No**: bars do not record the action support or behavior propensity | **Yes, for market/return forecasting** when labels, feature availability, and protected time splits are respected | **No**: no agent actions, fills, rewards, or episodes | Forecast research only; not a behavioral policy dataset |
| Historical strategy outputs, chart signals, or reconstructed fills from bar replay | **No** when the action probability/support was not prospectively logged | **Conditional** for outcome prediction on observed selected actions; label selection bias and replay status | **No**: reconstructed actions/rewards are not prospective behavior logs | Descriptive/supervised only; never relabel replay fills as observed |
| `ContextualOptionBandit` receipts and `ContextualExecutionBandit` decisions | **Potentially yes, one-step only** for their own prospective cohort: explicit support, known propensities, quote/context hashes, mature rewards, and persisted receipts are required | **Conditional** if mature, permitted labels are joined to decision-time features | **No, as currently implemented**: the policies are in-memory and not connected to the paper runner; sequential state/reward episodes are not persisted | Research prototypes, not currently an available durable cohort. See `docs/research/options-contextual-bandit-v1.md` and `docs/research/contextual-execution-bandit-v1.md` |
| Canonical paper OMS/accounting events, quote archive, manual paper decisions, or rejected/no-trade decisions | **Only after joining every decision to its eligible-action support and a real logged propensity**; deterministic/manual choices with unknown propensity are not OPE-ready | **Yes, conditionally**, for a predeclared outcome/forecast target with point-in-time features and matured, reconciled labels | **Only after complete state/action/fill/reward/next-state/done/provenance rows, rights checks, causal clocks, contiguous episodes, and fold/embargo assignment** | The typed trajectory schema and local builders exist, but no end-to-end session ingestion populates them. Current completeness is not demonstrated by the presence of separate ledger and quote modules |
| `artifacts/replay/trade-trace.jsonl`, synthetic stress data, and deterministic fixtures | **No** for observed behavior or policy value | **No** for market-performance claims; may test parsers, schemas, and robustness | **No** for policy-value claims; may test replay mechanics only | Testing/engineering fixtures, not financial outcome evidence |
| Trial lifecycle ledger (`docs/trials/ledger.jsonl`) and policy/approval lifecycle records | **No**: lifecycle events are not market action/reward observations | **No** market target | **No** market trajectory | Governance evidence only |

## Minimum evidence by learning task

### Supervised prediction

Required: a defined prediction target and horizon; feature values available no later than the
prediction clock; lawful research/retention rights; matured labels; corporate-action and instrument
lineage handling where applicable; and chronological validation with leakage purge/embargo. Action
probabilities are not needed for a pure forecasting target. If the target is a selected trade outcome,
report that it is conditional on the historical selection process and do not present it as an
unbiased estimate of all opportunities.

### Contextual bandits

Required at every decision: decision-time context, complete eligible-action set including
`NO_TRADE`, chosen action, actual behavior probabilities (or the explicit
`PROPENSITY_UNAVAILABLE` label), action/source provenance, and a mature after-cost outcome for the
chosen action. OPE additionally requires target-policy support and effective-sample-size checks.
The repository's one-step evaluator returns no valid OPE when behavior propensities are absent or a
target action has zero behavior support. The current bandit implementations are research-only and
in-memory, so their tested contracts do not imply a persisted cohort.

### Offline RL and sequential OPE

Required for every transition: immutable dataset/episode/policy/account identity; causal state and
decision clocks; complete action support and propensity; reconciled fill and reward provenance;
next state and terminal flag; explicit exclusions for unresolved fills, insufficient archived
quotes, and missing research/retention rights; and complete contiguous episodes. Add chronological,
correlated-session/source splits and holding-period embargo before training/evaluation. A sequence
of individually valid one-step bandit rows is not automatically a valid offline-RL dataset.

## Current repository verdict

**Currently adequate dataset populations:**

- **Supervised predictors:** the point-in-time bar dataset pipeline is suitable for its forecast
  target when its documented source/lineage and chronological split gates pass. This verdict does
  not extend to action selection or realized trade profitability.
- **Contextual bandits:** no durable paper cohort is evidenced. The option and execution policies
  can generate suitable prospective one-step records under their contracts, but their own docs
  state that persistence and paper-runner integration are absent.
- **Offline RL/sequential OPE:** **none currently evidenced as a populated, end-to-end dataset**.
  `learning/trajectory.py` now validates and exports caller-supplied rows and excludes invalid
  episodes, but a paper-session builder, durable decision ingestion, OPE fold assignment, and
  complete prospective coverage have not been demonstrated.
- **Replay traces and synthetic fixtures:** suitable for software tests only; classify as **none**
  for evidence of a profitable behavior policy.

Do not train or compare a policy until the specific dataset passes the evidence row above. Unknown
propensity, unsupported actions, replay-only outcomes, unverified rights, incomplete fills, or
future-available state values downgrade the data to supervised/descriptive use or **none**; they do
not get repaired by imputation or model-generated narratives.

## Source map

- Forecast dataset and purge contract: `src/financial_brain/forecasting/dataset.py`.
- Behavior row, causal clocks, eligibility, and Parquet manifest: `src/financial_brain/learning/trajectory.py`.
- Quote history and availability-scoped coverage: `src/financial_brain/forward_edge/quote_archive.py`.
- One-step support/propensity evaluator: `src/financial_brain/learning/off_policy.py`.
- Sequential trajectory OPE contract: `src/financial_brain/learning/sequential_ope.py`.
- Contextual option and execution bandit boundaries: `docs/research/options-contextual-bandit-v1.md` and `docs/research/contextual-execution-bandit-v1.md`.
- Dataset-level behavioral acceptance remains incomplete until paper-session ingestion creates a real prospective cohort.
