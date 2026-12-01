# Agent data boundary v1

`financial_brain.agents.data_boundary` validates a versioned, caller-declared flat finance-feature schema before a payload is serialized for research-agent context. Unknown fields and nested/arbitrary values are rejected, required fields must be present, text is bounded, non-finite numbers fail closed, and credential-shaped field names or values are redacted. A deterministic SHA-256 covers the sanitized payload; only redacted field names are reported.

This is an application serialization boundary. It does not infer that an arbitrary allowed field is ethically or legally appropriate, authenticate the schema owner, prevent direct filesystem/network access, isolate credentials at process level, or sanitize data outside callers that use this function. Agent adapters need to invoke it consistently, and untrusted workers still require OS/container isolation and adversarial end-to-end leakage tests.
