"""The release-provenance builder must read `git status --porcelain -z` without losing the first record's space.

`git()` used to strip its output. The first record of a modified tracked file is " M path", so the strip shifted
every column by one (`entry[3:]` gave "ocs/..." for "docs/..."), the declared generated output no longer matched,
and a clean checkout was recorded CLEAN by `build` but read back DIRTY by `--check`. CI never saw it because its
`coverage run` leaves an untracked `.coverage`, which makes both sides DIRTY.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "docs/edge-program/release-provenance.current.json"
ARTIFACT = "pytest-results.xml"
SOURCE = "src/financial_brain/strategies/example.py"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


@pytest.fixture
def provenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The real script, pointed at a throwaway repository that holds every file `build` reads."""
    spec = importlib.util.spec_from_file_location("build_release_provenance",
                                                  ROOT / "scripts" / "build_release_provenance.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files = {
        MANIFEST: "{}\n",
        "docs/edge-program/V3.0_PROGRESS.md": "# progress\n",
        "docs/edge-program/market-data-sources.v1.json": json.dumps({"sources": [{"status": "BLOCKED"}]}),
        "docs/edge-program/market-data-rights-review.v1.md": "# rights review\n",
        "docs/sources/algorithm-source-registry.json": "{}\n",
        "docs/strategies/four_node/source/xauusd_4node_reference.pine": "// reference\n",
        "docs/strategies/four_node/source/original_rules_2025-08-22.txt": "rules\n",
        SOURCE: "VALUE = 1\n",
    }
    for relative, text in files.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    _git(tmp_path, "config", "core.autocrlf", "false")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    for name, relative in {"OUTPUT": MANIFEST,
                           "CHANGELOG": "docs/edge-program/V3.0_PROGRESS.md",
                           "RIGHTS": "docs/edge-program/market-data-sources.v1.json",
                           "RIGHTS_REVIEW": "docs/edge-program/market-data-rights-review.v1.md"}.items():
        monkeypatch.setattr(module, name, tmp_path / relative)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def _rewrite_manifest(root: Path) -> None:
    """What `build` does to the tracked manifest: it sorts before every other path, so it is the first record."""
    (root / MANIFEST).write_text('{"rewritten": true}\n', encoding="utf-8")


def _run(provenance: ModuleType, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["build_release_provenance.py", *argv])
    return int(provenance.main())


def test_the_first_porcelain_record_keeps_its_leading_space(provenance: ModuleType) -> None:
    _rewrite_manifest(provenance.ROOT)
    assert provenance.git_records("status", "--porcelain", "-z") == [f" M {MANIFEST}"]


def test_a_declared_output_on_its_own_is_not_dirty(provenance: ModuleType) -> None:
    _rewrite_manifest(provenance.ROOT)
    assert provenance.source_dirty({MANIFEST}) is False


@pytest.mark.parametrize("with_declared_output", [True, False])
@pytest.mark.parametrize("edit", ["modified", "untracked", "deleted"])
def test_source_edits_are_dirty_with_or_without_a_declared_output(
        provenance: ModuleType, edit: str, with_declared_output: bool) -> None:
    root = provenance.ROOT
    if with_declared_output:
        _rewrite_manifest(root)
    if edit == "modified":
        (root / SOURCE).write_text("VALUE = 2\n", encoding="utf-8")
    elif edit == "untracked":
        (root / "scratch.py").write_text("VALUE = 3\n", encoding="utf-8")
    else:
        (root / SOURCE).unlink()
    assert provenance.source_dirty({MANIFEST}) is True


def test_build_then_check_agree_on_a_clean_checkout_without_coverage(
        provenance: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The two CI steps, minus the `.coverage` file that `coverage run` leaves behind."""
    root = provenance.ROOT
    (root / ARTIFACT).write_text("<testsuites/>\n", encoding="utf-8")
    assert _run(provenance, monkeypatch, "--test-artifact", ARTIFACT) == 0
    recorded = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    assert recorded["source"]["worktree"] == "CLEAN"
    assert recorded["release_gates"]["clean_worktree"] is True
    assert _run(provenance, monkeypatch, "--check") == 0
    assert "release provenance verified" in capsys.readouterr().out


def test_build_then_check_agree_when_a_coverage_file_makes_the_tree_dirty(
        provenance: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """The path CI takes today: an untracked `.coverage` is source-dirty on both sides, so the two agree."""
    root = provenance.ROOT
    (root / ARTIFACT).write_text("<testsuites/>\n", encoding="utf-8")
    (root / ".coverage").write_bytes(b"")
    assert _run(provenance, monkeypatch, "--test-artifact", ARTIFACT) == 0
    recorded = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    assert recorded["source"]["worktree"] == "DIRTY"
    assert recorded["release_gates"]["clean_worktree"] is False
    assert _run(provenance, monkeypatch, "--check") == 0


def test_check_rejects_a_source_edit_made_after_the_build(
        provenance: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    root = provenance.ROOT
    (root / ARTIFACT).write_text("<testsuites/>\n", encoding="utf-8")
    assert _run(provenance, monkeypatch, "--test-artifact", ARTIFACT) == 0
    (root / SOURCE).write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="worktree state has changed"):
        _run(provenance, monkeypatch, "--check")
