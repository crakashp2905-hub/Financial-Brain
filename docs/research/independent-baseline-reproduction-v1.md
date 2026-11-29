# Independent baseline reproduction gate v1

`fb research-campaign assess-novelty --claim CLAIM.json --trust-roots TRUST_ROOTS.json`
checks the prerequisite for asking a human to review a scientific-novelty claim. A
candidate cannot pass unless a separately identified evaluator has signed an exact
reproduction of the registered parent baseline.

## Evidence bound by the signature

The baseline and signed receipt must agree on the baseline hypothesis, algorithm SHA-256,
protocol SHA-256, point-in-time dataset-manifest SHA-256, environment-lock SHA-256,
runner SHA-256, and result SHA-256. The receipt uses Ed25519 and signs the canonical,
versioned payload. The evaluator ID must differ from both the agent candidate author and
the baseline author. The candidate hypothesis and algorithm fingerprint must differ from
the registered baseline.

The trust-roots input uses schema `fb.independent-evaluator-trust-roots.v1` and a list of
`evaluator_id`, `key_id`, and Base64 raw Ed25519 public keys. Provision this file through
an operator-controlled configuration channel, pin it outside candidate-controlled
storage, and review evaluator identity and key rotation out of band. A key supplied by
the candidate is not a trust root. This CLI verifies a supplied pin; it cannot prove the
organizational governance or physical independence of the key holder.

The claim input uses schema `fb.independent-novelty-claim.v1` and contains exactly
`candidate`, `baseline`, and `reproduction` objects. Their field names and the signed
payload are defined by `financial_brain.agents.independent_reproduction`. See
`tests/test_independent_reproduction.py` for a complete test-generated valid envelope;
it creates a temporary Ed25519 key and does not introduce a repository trust key.

## Result and limits

Exit code 0 means `baseline_reproduction_verified=true` and the claim is only
`ELIGIBLE_FOR_HUMAN_REVIEW`. Exit code 1 means the gate is blocked (missing pin, invalid
signature, identity conflict, or any fingerprint mismatch). Exit code 2 means malformed
input or command failure. The report has a SHA-256 digest and a hash-chained campaign
trace. `scientific_novelty_accepted` is always false: the gate does not independently run
the baseline, execute the candidate, judge novelty, validate profitability, or authorize
orders. The evaluator must run the frozen baseline independently and attest its observed
fingerprints; the human review process remains a separate required step.

The only in-repository campaign transition that accepts a novelty claim is
`Campaign.accept_novelty`. It re-verifies the signed receipt, binds a non-agent
`SCIENTIFIC_NOVELTY` approval to the exact gate-report hash and candidate hypothesis,
checks the approval window, and appends acceptance to the campaign's hash-chained trace.
The shared approval contract records a named human actor; it does not itself
cryptographically authenticate that person's identity, which remains an operator or
deployment concern.

This is an in-repository evidence-verification boundary, not OS-level isolation. A green
report proves that an attestation matches caller-pinned cryptographic evidence, subject to
the external trust-root governance described above.
