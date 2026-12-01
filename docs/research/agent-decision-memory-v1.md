# Agent decision memory v1

`AgentDecisionMemory` records immutable pre-outcome beliefs for an identified agent and model version. Each record binds the checkpoint and frozen-input SHA-256, hypothesis, known-as-of and record timestamps, belief, explicit uncertainty, and contradiction references. The schema has no accepted outcome-label field: attempts to provide `outcome_id` or observed outcome IDs fail closed.

SQLite update/delete triggers and a canonical hash chain preserve ordering and detect edits. Identical retries are idempotent; reusing an ID with changed content is rejected. Corrections append a new memory record that links the original and preserves agent, model, and hypothesis identity. The original remains queryable.

This local journal does not prove independent timestamp custody, source completeness, or model checkpoint authenticity. It is not wired into all agents or the live/paper runner, and no longitudinal calibration report yet compares prior beliefs with subsequently matured outcomes. Its status is therefore partial for the checklist's full agent-memory and prospective-audit requirements.
