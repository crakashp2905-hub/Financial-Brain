# Research campaign outcome archive v1

The optional `--archive PATH` flag on `fb research-campaign rehearse` stores terminal
`NO_EDGE_FOUND` and `REJECTED` campaign results in a SQLite archive. The default
rehearsal does not create a database; persistence is explicit and directed by the user.

Each record preserves hypothesis and parent IDs, family, outcome, sealed contract hash,
fixture byte hash, declared metrics, critique findings, and campaign trace hash. Records
are ordered and hash chained. SQLite triggers reject updates and deletes. Repeating an
identical outcome for the same hypothesis is idempotent; a changed result under that
hypothesis ID is rejected as a conflict. `ResearchOutcomeArchive.verify()` checks the
full chain and content hashes.

This archive proves the integrity of supplied fixture outcomes, not the authenticity or
completeness of their source data and not the scientific validity or profitability of a
strategy. SQLite triggers are application-level immutability controls, not protection
against an administrator who can replace the database file or schema.
