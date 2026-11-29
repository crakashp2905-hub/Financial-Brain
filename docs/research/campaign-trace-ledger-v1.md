# Campaign trace ledger v1

`financial_brain.agents.campaign_trace.CampaignTraceStore` is a small SQLite-backed
append-only audit store for research campaign evidence. Each campaign has its own
monotonic sequence and SHA-256 hash chain. A stable caller-supplied `event_id` makes
retries idempotent; reusing an event ID for different content is rejected.

Supported records are `PROMPT_CAPTURED`, `TOOL_CALL`, `CODE_REVISION`, `TEST_RUN`, and
`REJECTION`. Test failures must include a reason. Code revisions link to their parent
revision and include a diff digest and changed paths. Tool calls record decision,
request/response digests, and a reason when denied or failed.

Prompt events store the caller's **redacted prompt text**, its digest, purpose, and
template ID. The caller must remove credentials, personal data, and protected market
data before writing. The store rejects a prompt explicitly marked as containing
unredacted secrets; this flag is a caller assertion and is not a secret detector.

SQLite triggers reject ordinary row updates and deletes. `verify(campaign_id)` checks
sequence continuity, predecessor hashes, and event digests so modification, removal,
or reordering is detectable. This is an integrity check, not a digital signature: a
privileged operator can replace the database and its triggers. Keep the database in a
restricted research workspace and back it up independently.

The fixture-only `financial_brain.agents.research_campaign.Campaign` accepts an
optional store and matching campaign ID. In that mode, each campaign action is
durably appended before it is exposed in memory; reopening the same ID verifies and
reconstructs the campaign history. A malformed chain or a trace that mixes other
event kinds fails closed. Production campaign orchestration still needs to emit every
model prompt, tool call, code diff, test run, correction, and rejection; this
integration does not wire every agent path to the store.
