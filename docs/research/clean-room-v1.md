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
holdout-deny policy. It does **not** prove that an agent process on the host cannot open an
absolute path under the same OS identity, inspect shared Git objects, use the network, or
bypass Python APIs. The manifest explicitly sets `os_filesystem_isolation_verified` to
`false`; the protected store must remain outside all agent-visible roots. When the OCI
worker mounts inputs, every file must be under its declared clean-room source or scratch
root; the CLI rejects protected and unrelated paths before starting the runtime. The worker
sees only individually mounted read-only files, with network disabled. The `input_scope`
paths are caller declarations, not authenticated policy; an untrusted agent must not be able
to choose or rewrite them. An approved image/runtime, trusted scope provisioning, host
integration, and protected-store OS ACLs must still be verified before claiming host-level
direct filesystem denial. No protected dataset is read or evaluated by this command.

## Bounded worker execution

`fb research-sandbox run --request <json> [--runtime docker]` starts a worker in a
digest-pinned Docker-compatible OCI image that contains the trusted worker at
`/opt/financial-brain-sandbox/sandbox_worker.py`. The request names one handler, its import
allowlist, a JSON payload, and individually mounted input files. The container has no
network, a read-only root, dropped Linux capabilities, a non-root user, bounded CPU,
memory, process count, ephemeral scratch, and host-enforced wall-clock, input-payload,
and output caps.
The worker cannot mount or inspect host paths that were not listed as read-only inputs.
The configured image must already exist locally and match its SHA-256 digest; image pulls
are disabled. Missing runtime or image fails closed; there is no host-process fallback.

Example request:

```json
{
  "image": "registry.example/research-worker@sha256:<64 lowercase hex characters>",
  "module": "financial_brain.research.worker",
  "handler": "evaluate",
  "payload": {"candidate_id": "candidate-001"},
  "input_scope": {
    "source_root": "D:/agent-runs/source",
    "scratch_root": "D:/agent-runs/scratch/campaign-001",
    "protected_holdout_root": "D:/protected/holdouts"
  },
  "input_files": ["D:/agent-runs/source/snapshot.json"],
  "import_allowlist": ["financial_brain", "json", "math"],
  "limits": {
    "cpu_cores": 1,
    "memory_bytes": 536870912,
    "scratch_bytes": 67108864,
    "wall_seconds": 30,
    "pids": 32,
    "payload_bytes": 1048576,
    "output_bytes": 1048576
  }
}
```

Every request that mounts `input_files` must now provide all three `input_scope` roots.
The source, scratch and protected roots must exist and be pairwise disjoint. Each mounted
file is resolved and checked against the mediated clean-room read policy; only files under
the declared source or scratch root can be mounted. Protected-holdout and unrelated paths
are rejected before the OCI runtime starts when the supplied roots are accurate. Requests
with no mounted inputs may omit `input_scope`; the scope roots must be provisioned by a
trusted orchestrator and kept outside agent write access.

This is a fail-closed OCI integration and policy implementation, not evidence that an
approved, pinned research image/runtime has been provisioned or that Windows and Linux
isolation have passed an adversarial integration test. Until those deployment checks and
the protected-store ACL verification pass, SL-26-10 and end-to-end direct holdout denial
remain PARTIAL.
