# Research clean-room worktrees and protected holdouts v1

`fb research-clean-room prepare` creates a detached Git worktree at one exact commit for
scratch research. It refuses a dirty source checkout, a reused run path, an invalid commit,
or overlapping source, scratch and protected-holdout directories. The source worktree stays
unchanged, and the protected dataset path is not copied into or disclosed by the manifest.

The manifest records the source commit and tree, agent/run identity, hash-bound policy,
allowed scratch actions, denied protected actions, and the absence of order authority. The
mediated path policy allows reading the checked-out source and scratch worktree, and writing
only inside the scratch worktree. It denies protected-holdout paths, unrelated paths, source
writes, secrets, entitlement changes, broker orders and network actions to the agent
interface. Unknown actions are denied.

Example:

```text
fb research-clean-room prepare \
  --repo D:/work/Financial-Brain \
  --scratch-root D:/research-scratch \
  --protected-holdout-root D:/protected/holdouts \
  --commit <full-commit-sha> \
  --run-id campaign-2026-11-29-001 \
  --agent-id research-agent-v1
```

This command creates source isolation through Git worktrees and an application-level
holdout-deny policy. It does **not** prove that an agent process cannot open an absolute path
under the same OS identity, inspect shared Git objects, use the network, or bypass Python
APIs. The manifest explicitly sets `os_filesystem_isolation_verified` to `false`; the
protected store must remain outside all agent-visible roots, and OS identity/process
isolation is required before claiming direct filesystem denial. That process boundary is
tracked separately under SL-26-10. No protected dataset is read or evaluated by this
command.
