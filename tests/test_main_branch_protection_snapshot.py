from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "docs/edge-program/main-branch-protection.v1.json"
EXPECTED = {
    "test (ubuntu-24.04)",
    "test (windows-latest)",
    "reproducibility (ubuntu-24.04)",
    "reproducibility (windows-2022)",
}


def test_main_branch_protection_readback_has_strict_required_checks_and_zero_approvals() -> None:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert snapshot["repository"] == "crakashp2905-hub/Financial-Brain"
    assert snapshot["branch"] == "main"
    assert snapshot["required_status_checks"]["strict"] is True
    assert set(snapshot["required_status_checks"]["contexts"]) == EXPECTED
    assert snapshot["required_pull_request_reviews"]["required_approving_review_count"] == 0
    assert snapshot["enforce_admins"] is True
    assert snapshot["observed_at_utc"]
