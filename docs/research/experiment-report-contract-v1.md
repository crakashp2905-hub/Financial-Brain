# Experiment report contract v1

`ExperimentReport` emits one frozen report in machine-readable JSON and a human-readable rationale. The machine record carries trial/family/universe/horizon, verdict, gross expected edge, costs, reconciled net edge, uncertainty, sample size, capacity, risk budget, point-in-time provenance, engineering-validation evidence, limitations and availability time.

The renderer keeps economic outcomes separate from engineering checks and labels the latter **not performance evidence**. No test count is exposed as an experimental result or a basis for a success claim. Net expected edge is validated as gross expected edge minus expected costs; the report requires nonempty rationale, limitations, and typed provenance.

The report is a schema/rendering contract. Data quality, statistical validity and economic truth still depend on the evaluator and linked evidence.
