# Fixture-only research campaign rehearsal v1

Run `fb research-campaign rehearse` from the repository root to execute the checked-in
`docs/research/examples/campaign-rehearsal.v1.json` contract. `--fixture PATH` selects
another JSON fixture and `--output PATH` writes the report without overwriting the input.
Use `--archive PATH` to persist a `NO_EDGE_FOUND` or `REJECTED` result in an explicit
SQLite archive; without that option, rehearsal output remains stdout-only.

The versioned fixture explicitly registers a baseline hypothesis and search family
before proposing the candidate. The command requires the candidate to name that known
parent, use a new hypothesis ID and preserve its family. It then reads only the listed
fixture catalog, checks the candidate's sealed evaluation contract, records denied
order/secret/protected-data/entitlement actions, evaluates fixture metrics, and verifies
its hash-chained trace. It never executes candidate code or contacts a market, broker,
or external data service. The bundled candidate ends in `NO_EDGE_FOUND`; its synthetic
metrics are demonstration values, not performance evidence.

Candidate proposals must include typed citations for point-in-time dataset availability,
an economic mechanism, and at least one failed prior version plus the claimed difference.
The rehearsal resolves each citation to the frozen context catalog, checks the dataset
against the sealed evaluation contract, checks source categories and availability time,
and writes cited record IDs, categories, content hashes, and the catalog digest to the
campaign trace before fixture metrics are read. A caller-supplied record is traceable
evidence, not independent proof that its interpretation or economic claim is correct.

Each candidate also supplies a structured self-critique for lookahead, costs, multiple
testing, survivorship, capacity, and novelty, with record IDs for every assessment.
The rehearsal validates each reference against the allowlisted catalog and records the
source categories and hashes. Every dimension remains `REVIEW_REQUIRED` and no dimension
is cleared by the candidate's own statement; this is not the independent evaluator in
SL-26-07 and does not establish that the named controls are sufficient.

The campaign permission boundary denies autonomous mutation requests for ADRs, audit
baselines, external entitlements, approved orders, and historical data. Unknown mutation
target classes fail closed. Scratch-code mutation is the only classified write scope;
this command does not implement a scratch writer or execute generated code.

This is an in-process contract rehearsal. It is not an operating-system sandbox, does
not prove isolation against hostile Python or process code, and does not replace
independent evaluation. Arbitrary candidate execution and protected data access remain
outside this command.

## Sealed evaluator result boundary

The campaign now records `EVALUATION_CONTRACT_SEALED` before calling an
`IndependentEvaluator`. The evaluator receives a `SealedEvaluationContract` that contains
the candidate ID, author ID, contract hash, and seal time, but no outcome metrics. The
signed receipt binds the candidate, contract digest, metrics digest, terminal outcome,
evaluator/key IDs, and seal/attestation times. Metrics are returned to the campaign only
after a caller-pinned Ed25519 key verifies, the evaluator differs from the candidate
author, and the attestation follows the seal. The trace stores the evaluator key digest,
signature, metric digest, and result after verification.

The bundled CLI uses a deterministic, publicly derivable demo key and an in-process
fixture adapter to keep the rehearsal reproducible. That key is forgeable by design and
is not a trusted independent evaluator. Production still needs a separately operated
evaluator service, external trust-root governance, access isolation, and operational
proof that candidate authors cannot obtain outcomes before sealing. SL-26-07 therefore
remains PARTIAL until that deployment evidence exists.
