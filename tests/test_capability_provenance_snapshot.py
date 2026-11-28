from __future__ import annotations

import json

from scripts.validate_capability_provenance_snapshot import MANIFEST, PR_SNAPSHOT, validate


def _inputs() -> tuple[dict, dict]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    snapshot = json.loads(PR_SNAPSHOT.read_text(encoding="utf-8"))
    return manifest, snapshot


def test_current_capability_provenance_snapshot_has_exact_sources_and_edges() -> None:
    manifest, snapshot = _inputs()
    assert validate(manifest, snapshot) == []

    sources = {row["source_id"]: row for row in manifest["sources"]}
    assert sources["main"]["commit_sha"] == manifest["capture_basis"]["current_main_sha"]
    assert sources["PR-37"]["base"]["sha"] == sources["main"]["commit_sha"]
    assert sources["PR-38"]["base"]["sha"] == sources["PR-36"]["head"]["sha"]
    assert sources["PR-40"]["merge_commit_sha"] == sources["PR-40"]["current_main_relation"]["merge_base_sha"]
    assert sources["PR-39"]["current_main_relation"]["status"] == "diverged"
    assert all(len(row["capability_registry"]["git_blob_sha1"]) == 40 for row in sources.values())
    assert snapshot["query"]["captured_pr_numbers"] == [34, 36, 37, 38, 39]


def test_provenance_validator_rejects_stale_pull_request_head() -> None:
    manifest, snapshot = _inputs()
    pr36 = next(row for row in snapshot["pull_requests"] if row["number"] == 36)
    pr36["head"]["sha"] = "0" * 40

    errors = validate(manifest, snapshot)

    assert "PR #36 head SHA differs from open-PR snapshot" in errors
