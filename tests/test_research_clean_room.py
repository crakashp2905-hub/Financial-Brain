from __future__ import annotations

import json
import tempfile
import subprocess
from pathlib import Path

import pytest

from financial_brain.research.clean_room import (
    ALLOWED_AGENT_ACTIONS,
    DENIED_AGENT_ACTIONS,
    CleanRoomError,
    agent_action_allowed,
    authorize_path_access,
    prepare_clean_room,
)


@pytest.fixture
def git_roots():
    # Windows pytest's default temp root is long enough for Git's default hook template
    # paths to exceed MAX_PATH. A short disposable repo under the checkout avoids that.
    temporary = tempfile.TemporaryDirectory(prefix="fbcr-", dir=Path(__file__).resolve().parents[1])
    tmp_path = Path(temporary.name)
    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "--initial-branch=main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Clean Room Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "clean-room@example.invalid"], check=True)
    (repo / "source.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "source.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "fixture source"], check=True,
                   capture_output=True)
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    holdout = tmp_path / "protected-holdout"
    holdout.mkdir()
    (holdout / "sealed.json").write_text('{"secret":true}', encoding="utf-8")
    yield repo, scratch, holdout, commit
    for path in scratch.iterdir():
        if path.is_dir() and (path / ".git").is_file():
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(path)],
                           check=False, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "prune"], check=False, capture_output=True)
    temporary.cleanup()


def test_prepares_clean_detached_worktree_and_never_discloses_holdout_path(git_roots) -> None:
    repo, scratch, holdout, commit = git_roots
    report = prepare_clean_room(repo_path=repo, scratch_root=scratch, protected_holdout_root=holdout,
                                commit=commit, run_id="run-001", agent_id="agent-test")
    worktree = Path(report["scratch_worktree"])
    assert report["source_commit"] == commit
    assert report["source_clean_at_creation"] is True
    assert report["protected_holdout"]["agent_api_access"] == "DENIED"
    assert report["protected_holdout"]["path_disclosed"] is False
    assert report["isolation_level"] == "GIT_WORKTREE_ONLY"
    assert report["os_filesystem_isolation_verified"] is False
    assert str(holdout) not in json.dumps(report)
    assert (worktree / "source.py").read_text(encoding="utf-8") == "value = 1\n"
    assert not (worktree / "sealed.json").exists()
    assert subprocess.check_output(["git", "-C", str(worktree), "rev-parse", "HEAD"], text=True).strip() == commit
    assert not subprocess.check_output(["git", "-C", str(worktree), "status", "--porcelain"], text=True).strip()
    assert not subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True).strip()
    manifest = json.loads(Path(report["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["manifest_sha256"] == report["manifest_sha256"]
    assert authorize_path_access(operation="READ", path=worktree / "source.py", source_root=repo,
                                 scratch_root=worktree, protected_holdout_root=holdout)
    assert authorize_path_access(operation="WRITE", path=worktree / "candidate.py", source_root=repo,
                                 scratch_root=worktree, protected_holdout_root=holdout)
    assert not authorize_path_access(operation="READ", path=holdout / "sealed.json", source_root=repo,
                                     scratch_root=worktree, protected_holdout_root=holdout)
    assert not authorize_path_access(operation="WRITE", path=repo / "source.py", source_root=repo,
                                     scratch_root=worktree, protected_holdout_root=holdout)
    assert not authorize_path_access(operation="READ", path=scratch.parent / "outside.txt", source_root=repo,
                                     scratch_root=worktree, protected_holdout_root=holdout)


@pytest.mark.parametrize("action", sorted(DENIED_AGENT_ACTIONS | {"UNKNOWN", "READ_PROTECTED_HOLDOUT"}))
def test_unapproved_agent_actions_are_denied(action: str) -> None:
    assert all(agent_action_allowed(allowed) for allowed in ALLOWED_AGENT_ACTIONS)
    assert not agent_action_allowed(action)


def test_rejects_dirty_source_repository(git_roots) -> None:
    repo, scratch, holdout, commit = git_roots
    (repo / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(CleanRoomError, match="must be clean"):
        prepare_clean_room(repo_path=repo, scratch_root=scratch, protected_holdout_root=holdout,
                           commit=commit, run_id="run-dirty", agent_id="agent-test")


def test_rejects_scratch_path_inside_protected_holdout(git_roots) -> None:
    repo, _, holdout, commit = git_roots
    with pytest.raises(CleanRoomError, match="disjoint"):
        prepare_clean_room(repo_path=repo, scratch_root=holdout, protected_holdout_root=holdout,
                           commit=commit, run_id="run-overlap", agent_id="agent-test")


def test_rejects_manifest_inside_new_worktree_before_creation(git_roots) -> None:
    repo, scratch, holdout, commit = git_roots
    with pytest.raises(CleanRoomError, match="manifest must not be stored"):
        prepare_clean_room(repo_path=repo, scratch_root=scratch, protected_holdout_root=holdout,
                           commit=commit, run_id="run-manifest", agent_id="agent-test",
                           manifest_path=scratch / "run-manifest" / "manifest.json")
    assert not (scratch / "run-manifest").exists()


def test_rejects_existing_run_path_without_overwriting(git_roots) -> None:
    repo, scratch, holdout, commit = git_roots
    (scratch / "run-used").mkdir()
    marker = scratch / "run-used" / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")
    with pytest.raises(CleanRoomError, match="already exists"):
        prepare_clean_room(repo_path=repo, scratch_root=scratch, protected_holdout_root=holdout,
                           commit=commit, run_id="run-used", agent_id="agent-test")
    assert marker.read_text(encoding="utf-8") == "preserve"


def test_cli_prepares_clean_room_and_emits_hash_bound_policy(git_roots, capsys) -> None:
    from financial_brain.cli import main

    repo, scratch, holdout, commit = git_roots
    assert main(["research-clean-room", "prepare", "--repo", str(repo), "--scratch-root", str(scratch),
                 "--protected-holdout-root", str(holdout), "--commit", commit,
                 "--run-id", "cli-run", "--agent-id", "agent-cli"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source_commit"] == commit
    assert report["protected_holdout"]["agent_api_access"] == "DENIED"
    assert report["execution_authority"] == "NONE"
