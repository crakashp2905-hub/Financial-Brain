# Campaign hypothesis lineage v1

`Campaign.register_baseline_hypothesis()` pins a baseline hypothesis ID to one search
family before any generated candidate can be rehearsed. `Campaign.rehearse()` requires
the candidate's parent to exist, the child ID to be new, and the child's family ID to
match its parent's. Descendants can therefore extend a registered hypothesis chain,
but cannot silently switch families or reuse an existing ID.

Baseline registrations and candidate proposals are written to the campaign event log.
When the durable campaign store is enabled, the chain is verified and lineage is
reconstructed on reopen. Durable campaigns must register baselines through the logged
method so roots cannot exist only in process memory.

The one-command fixture rehearsal requires an explicit baseline object in its input
contract. Missing roots and candidates that change families are rejected before any
fixture metrics are accepted.

The lineage control does not decide whether a candidate is economically novel or
profitable. Independent baseline reproduction, multiple-testing controls, and human
promotion gates remain separate requirements.
