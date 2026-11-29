# Campaign tool permissions v1

`CampaignTool`, `ToolDecision`, `ToolEffect`, `ToolScope` and immutable
`ToolPermission` records define the campaign control-plane policy. The registry is
read-only and maps each known tool to one explicit effect, decision, scope and reason.

Allowed actions are limited to proposing DSL in research context, writing to a
disposable scratch scope, running sealed fixture evaluations, and requesting human
review. Broker orders, secret reads, protected-holdout reads and entitlement changes
are explicitly denied. Unknown action names are also denied. Each attempt writes the
typed decision, effect, scope, and reason to the campaign trace. The existing boolean
`Campaign.authorize()` interface delegates to the typed registry.

This is a deterministic policy decision point for the fixture campaign. It does not
bind operating-system permissions, isolate a process, implement the file-writing or
backtest tools, or connect to a broker. Those runtime enforcement requirements remain
separate checklist work.
