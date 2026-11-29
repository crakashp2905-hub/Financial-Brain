from __future__ import annotations

import os
from pathlib import Path

import pytest

from financial_brain.research.oci_sandbox import SandboxError, SandboxLimits, SandboxRequest, run_sandboxed


IMAGE = os.environ.get("FB_TEST_SANDBOX_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="requires an explicitly provisioned OCI test image")


def _request(handler: str, payload: dict, *, input_files=(), limits=None) -> SandboxRequest:
    source_root = Path(input_files[0]).resolve().parent if input_files else None
    scratch_root = source_root.parent / "scratch" if source_root else None
    protected_root = source_root.parent / "protected" if source_root else None
    for root in (scratch_root, protected_root):
        if root is not None:
            root.mkdir(parents=True, exist_ok=True)
    return SandboxRequest(
        image=IMAGE or "",
        module="sandbox_probe",
        handler=handler,
        payload=payload,
        input_files=tuple(input_files),
        source_root=source_root,
        scratch_root=scratch_root,
        protected_holdout_root=protected_root,
        import_allowlist=("sandbox_probe", "pathlib", "time", "io", "_io"),
        limits=limits or SandboxLimits(),
    )


def test_real_container_reads_only_declared_files_and_has_bounded_scratch(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    allowed = source_root / "snapshot.json"
    allowed.write_text("scoped-snapshot", encoding="utf-8")
    forbidden = tmp_path / "portfolio-secret.json"
    forbidden.write_text("private-portfolio", encoding="utf-8")
    report = run_sandboxed(_request("inspect_inputs", {
        "unmounted_host_path": str(forbidden),
    }, input_files=(allowed,)))
    assert report.result == {"outside": "DENIED", "scratch_exists": True, "selected": "scoped-snapshot"}


def test_real_container_wall_clock_limit_stops_worker() -> None:
    request = _request("sleep_forever", {}, limits=SandboxLimits(wall_seconds=2))
    with pytest.raises(SandboxError, match="wall-clock limit"):
        run_sandboxed(request)


def test_real_container_scratch_size_is_enforced() -> None:
    request = _request("fill_scratch", {"bytes": 2 * 1024 * 1024},
                       limits=SandboxLimits(scratch_bytes=1024 * 1024))
    with pytest.raises(SandboxError, match="worker failed"):
        run_sandboxed(request)
