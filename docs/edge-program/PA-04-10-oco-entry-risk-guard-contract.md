# PA-04-10: block new exposure during unresolved OCO cancellation

The durable OCO journal already records a sibling-cancel request as
`CANCEL_PENDING` and a late fill race as `UNKNOWN`. The forward paper runner now
checks these states before accepting another paper intent. New exposure is
blocked until cancellation is confirmed or the race is reconciled; the rejected
intent is not written.

The guard uses session-scoped OCO control orders from the shared order journal.
An armed but otherwise healthy OCO group does not block unrelated entries. A
pending sibling cancellation or unknown race does. Session close continues to
refuse both states.

The regression suite verifies that an OCO stop fill followed by a pending
sibling cancellation blocks a new paper intent before any intent write. This
does not automate universal position flattening or exchange cancel behavior.
OCO pairing remains caller-driven and post-race position reconciliation still
requires an account-risk workflow, so PA-04-10 remains PARTIAL.
