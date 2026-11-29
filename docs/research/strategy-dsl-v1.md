# Restricted research strategy DSL v1

`research_strategy_dsl.py` compiles two boolean expressions (entry and exit) into a
content-hashed JSON tree. It parses Python expression syntax into this data format, but
never compiles or executes generated Python. Dynamic imports, function lookup, attributes,
indexing, comprehensions, lambdas, assignments, file access, network access, environment
access, credentials and broker operations are not part of the language.

The program binds to:

- a caller-supplied evaluation-contract SHA-256;
- language version `1.0`;
- the static import allowlist (Python standard-library `operator`) and
  feature, operator and size-limit registry SHA-256.

Only registered numeric features and primitive operations are accepted. The interpreter
uses fixed standard-library operator functions over finite one-dimensional columns
supplied by the caller. It has no third-party runtime dependency, so registry and example
program hashes do not vary with the installed NumPy version. It rejects mismatched lengths,
missing or non-finite inputs, unregistered columns, oversized snapshots, non-boolean
signals, invalid arithmetic and tampered programs. It returns signal counts and hashes
only through the CLI; it does not compute fills, P&L, trade performance or execution
permission.

## Compile and evaluate

```text
fb research-dsl compile \
  --strategy-id demo-breakout-v1 \
  --contract-sha256 2450a08093ea3d247b984dd46f5e0beda1a30ebb34a0236ae43078980de438a5 \
  --entry "(return_1d > 0.01) and (volume > 100000)" \
  --exit "close < vwap" \
  --output demo-breakout.dsl.json

fb research-dsl evaluate \
  --program demo-breakout.dsl.json \
  --data docs/research/examples/strategy-dsl-data.v1.json \
  --output demo-breakout.signals.json
```

The checked-in program and data files are synthetic parser examples; hashes and signals
are not market evidence. A caller remains responsible for supplying point-in-time feature
snapshots with valid source permissions and matching the pinned data manifest. This DSL
does not provide OS-level process isolation, wall-clock/CPU quotas, holdout access control,
or a safe execution environment for arbitrary Python; those remain separate checklist
requirements.
