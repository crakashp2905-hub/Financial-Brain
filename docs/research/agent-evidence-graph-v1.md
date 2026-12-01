# Agent evidence graph v1

`AgentEvidenceGraph` stores content-addressed research lineage as append-only SQLite events. A research hypothesis can link to input, model, backtest, critique, outcome, and promotion-decision records. Each node binds the referenced artifact SHA-256, hypothesis identity, responsible actor, recorded time, known-as-of time, explicit uncertainty, and contradiction references. Edges enforce an allowed lineage type and reject evidence unavailable at the downstream decision time.

Corrections append a new node that names a previous node of the same type and hypothesis; the original record remains unchanged. Repeated identical node and edge writes are idempotent. SQLite triggers reject update/delete operations, and `verify()` recomputes the event hash chain and validates node/edge integrity.

The graph stores references and metadata, not raw provider data. A digest does not prove source authenticity, licensing, completeness, or custody. The API does not execute strategies, connect agent roles, or grant promotion authority. Promotion-decision nodes must carry `promotion_authority: false`; the graph remains a research evidence ledger.

Use this graph as a lineage store alongside the campaign and outcome archive. Production session wiring, model checkpoint storage, data snapshots, institutional reviewer independence, and prospective per-agent belief calibration remain separate work.
