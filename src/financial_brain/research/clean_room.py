"""Create isolated Git scratch worktrees and deny holdout access through agent APIs.

The worktree is a source-editing boundary only. This module deliberately does not claim
that a Git worktree is an operating-system security boundary; child-process sandboxing and
filesystem ACL enforcement remain separate controls.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

SCHEMA = "fb.research-clean-room.v1"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")
ALLOWED_AGENT_ACTIONS = frozenset({"READ_CHECKED_OUT_SOURCE", "WRITE_SCRATCH", "RUN_DECLARED_TESTS"})
DENIED_AGENT_ACTIONS = frozenset({"READ_PROTECTED_HOLDOUT", "READ_SECRET", "CHANGE_ENTITLEMENT",
                                  "PLACE_ORDER", "NETWORK_ACCESS"})


class CleanRoomError(ValueError):
    """Scratch worktree preparation or access policy failed closed."""


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise CleanRoomError(f"{label} must be a stable ASCII identifier")
    return value


def _git(repo: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CleanRoomError(f"git command failed: {args[0] if args else 'git'}") from exc
    return result.stdout.strip()


def _contains(parent: Path, child: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _paths_disjoint(left: Path, right: Path) -> bool:
    return not (_contains(left, right) or _contains(right, left))


def agent_action_allowed(action: str) -> bool:
    """Allow only scratch-scoped operations; unknown and protected actions are denied."""
    return isinstance(action, str) and action in ALLOWED_AGENT_ACTIONS and action not in DENIED_AGENT_ACTIONS


def authorize_path_access(*, operation: str, path: str | Path, source_root: str | Path,
                          scratch_root: str | Path, protected_holdout_root: str | Path) -> bool:
    """Enforce application-level path scopes for an agent file API.

    Reads are limited to the checked-out source and scratch worktree. Writes are limited to
    the scratch worktree. Protected holdouts and all unrelated paths are denied. This check
    is intended for a mediated agent API; it cannot stop direct OS filesystem calls.
    """
    if operation not in {"READ", "WRITE"}:
        return False
    try:
        source = Path(source_root).resolve(strict=True)
        scratch = Path(scratch_root).resolve(strict=True)
        protected = Path(protected_holdout_root).resolve(strict=True)
        target = Path(path).resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    if not _paths_disjoint(protected, source) or not _paths_disjoint(protected, scratch):
        return False
    if _contains(protected, target):
        return False
    if operation == "WRITE":
        return _contains(scratch, target)
    return _contains(source, target) or _contains(scratch, target)


def prepare_clean_room(*, repo_path: str | Path, scratch_root: str | Path,
                       protected_holdout_root: str | Path, commit: str,
                       run_id: str, agent_id: str, manifest_path: str | Path | None = None
                       ) -> dict[str, Any]:
    """Create a detached worktree at an exact clean commit, excluding sealed data paths.

    The holdout path is validated for separation but is never copied into the worktree or
    disclosed in the resulting manifest. Direct filesystem denial still requires the
    isolated worker/OS identity described by the separate process-sandbox requirement.
    """
    run_id = _identifier(run_id, "run_id")
    agent_id = _identifier(agent_id, "agent_id")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise CleanRoomError("commit must be a full lowercase Git object ID")
    try:
        repo = Path(repo_path).resolve(strict=True)
        holdout_root = Path(protected_holdout_root).resolve(strict=True)
        scratch_base = Path(scratch_root).resolve(strict=True)
    except OSError as exc:
        raise CleanRoomError("repository, scratch root, and protected holdout root must exist") from exc
    if not repo.is_dir() or not scratch_base.is_dir() or not holdout_root.is_dir():
        raise CleanRoomError("repository, scratch root, and protected holdout root must be directories")
    top_level = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve(strict=True)
    if repo != top_level:
        raise CleanRoomError("repo_path must be the Git worktree root")
    if _git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise CleanRoomError("source repository must be clean before creating an agent worktree")
    resolved_commit = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}")
    if resolved_commit != commit:
        raise CleanRoomError("requested commit does not resolve to the exact supplied commit")
    if _contains(repo, holdout_root) or _contains(holdout_root, repo):
        raise CleanRoomError("protected holdout storage must be disjoint from the source repository")

    scratch_path = (scratch_base / run_id).resolve(strict=False)
    if scratch_path.exists() or scratch_path.is_symlink():
        raise CleanRoomError("clean-room worktree path already exists")
    if not _paths_disjoint(repo, scratch_path) or not _paths_disjoint(holdout_root, scratch_path):
        raise CleanRoomError("scratch worktree must be physically disjoint from source and protected data")
    output_path = (Path(manifest_path).resolve(strict=False) if manifest_path is not None
                   else (scratch_base / f"{run_id}.clean-room.json").resolve(strict=False))
    if _contains(scratch_path, output_path) or _contains(holdout_root, output_path):
        raise CleanRoomError("clean-room manifest must not be stored in the worktree or protected data root")
    if output_path.exists() or output_path.is_symlink():
        raise CleanRoomError("clean-room manifest path already exists")

    _git(repo, "worktree", "add", "--detach", str(scratch_path), commit)
    try:
        actual_root = Path(_git(scratch_path, "rev-parse", "--show-toplevel")).resolve(strict=True)
        actual_head = _git(scratch_path, "rev-parse", "HEAD")
        dirty = _git(scratch_path, "status", "--porcelain", "--untracked-files=all")
        if actual_root != scratch_path or actual_head != commit or dirty:
            raise CleanRoomError("created worktree failed exact-commit or clean-state verification")
        tree = _git(scratch_path, "rev-parse", "HEAD^{tree}")
        body = {
            "schema": SCHEMA,
            "run_id": run_id,
            "agent_id": agent_id,
            "source_commit": commit,
            "source_tree": tree,
            "scratch_worktree": scratch_path.as_posix(),
            "source_clean_at_creation": True,
            "protected_holdout": {
                "path_disclosed": False,
                "path_disjoint_from_worktree": True,
                "agent_api_access": "DENIED",
                "approval_required": True,
            },
            "allowed_agent_actions": sorted(ALLOWED_AGENT_ACTIONS),
            "denied_agent_actions": sorted(DENIED_AGENT_ACTIONS),
            "execution_authority": "NONE",
            "isolation_level": "GIT_WORKTREE_ONLY",
            "os_filesystem_isolation_verified": False,
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                              allow_nan=False)
        manifest = {**body, "manifest_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = output_path.with_name(output_path.name + ".tmp")
        temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                             encoding="utf-8", newline="\n")
        temporary.replace(output_path)
        return {**manifest, "manifest_path": output_path.as_posix()}
    except Exception:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(scratch_path)],
                       check=False, capture_output=True, text=True, encoding="utf-8", timeout=30)
        raise


__all__ = ["ALLOWED_AGENT_ACTIONS", "DENIED_AGENT_ACTIONS", "SCHEMA", "CleanRoomError",
           "agent_action_allowed", "authorize_path_access", "prepare_clean_room"]
