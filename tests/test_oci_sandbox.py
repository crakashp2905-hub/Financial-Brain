from __future__ import annotations

import io
import sys
import types
from pathlib import Path

import pytest

from financial_brain.research.oci_sandbox import (
    SandboxError,
    SandboxLimits,
    SandboxRequest,
    build_oci_command,
    run_sandboxed,
)
from financial_brain.research import sandbox_worker


IMAGE = "registry.example/research-worker@sha256:" + "a" * 64


def _input_roots(tmp_path: Path) -> tuple[Path, Path, Path]:
    roots = tuple(tmp_path / name for name in ("source", "scratch", "protected"))
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
    return roots


def test_command_is_digest_pinned_non_networked_and_resource_bounded(tmp_path: Path) -> None:
    source_root, scratch_root, protected_root = _input_roots(tmp_path)
    source = source_root / "snapshot.json"
    source.write_text("{}", encoding="utf-8")
    request = SandboxRequest(
        image=IMAGE,
        module="financial_brain.research.worker",
        handler="evaluate",
        payload={"candidate": "strategy-1"},
        input_files=(source,),
        source_root=source_root,
        scratch_root=scratch_root,
        protected_holdout_root=protected_root,
        import_allowlist=("financial_brain", "json", "decimal"),
        limits=SandboxLimits(cpu_cores=0.5, memory_bytes=128 * 1024**2,
                             scratch_bytes=2 * 1024**2, wall_seconds=11, pids=7),
    )

    argv = build_oci_command(request, "docker", "fb-test-worker")

    assert "--network=none" in argv
    assert "--interactive" in argv
    assert "--read-only" in argv
    assert "--cpus=0.5" in argv
    assert "--memory=134217728" in argv
    assert "--memory-swap=134217728" in argv
    assert "--pids-limit=7" in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--shm-size=1m" in argv
    assert "--tmpfs=/sandbox/scratch:rw,noexec,nosuid,nodev,size=2097152,mode=1777" in argv
    assert "--pull=never" in argv
    assert "--entrypoint=/usr/local/bin/python" in argv
    assert "--mount" in argv
    mount = argv[argv.index("--mount") + 1]
    assert str(source.resolve()) in mount
    assert "destination=/sandbox/inputs/0,readonly" in mount
    assert "/opt/financial-brain-sandbox/sandbox_worker.py" in argv


@pytest.mark.parametrize("image", ["latest", "repo:tag", "repo@sha256:abcd"])
def test_unpinned_images_are_rejected(image: str) -> None:
    request = SandboxRequest(image, "worker", "run", {})
    with pytest.raises(SandboxError, match="sha256 image ID or digest"):
        build_oci_command(request, "docker", "container")


def test_local_immutable_image_id_is_accepted() -> None:
    image_id = "sha256:" + "b" * 64
    argv = build_oci_command(SandboxRequest(image_id, "worker", "run", {}), "docker", "container")
    assert image_id in argv


def test_invalid_resource_limits_are_rejected() -> None:
    request = SandboxRequest(IMAGE, "worker", "run", {},
                             limits=SandboxLimits(memory_bytes=1024))
    with pytest.raises(SandboxError, match="memory_bytes"):
        build_oci_command(request, "docker", "container")


def test_worker_payload_limit_is_enforced_before_launch(monkeypatch) -> None:
    request = SandboxRequest(IMAGE, "worker", "run", {"value": "x" * 2048},
                            limits=SandboxLimits(payload_bytes=1024))
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: "fake-oci")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.Popen",
                        lambda *args, **kwargs: pytest.fail("oversized payload must not launch"))
    with pytest.raises(SandboxError, match="payload limit"):
        run_sandboxed(request, runtime="fake-oci")


def test_symlink_input_is_rejected(tmp_path: Path) -> None:
    source_root, scratch_root, protected_root = _input_roots(tmp_path)
    target = source_root / "real.json"
    target.write_text("{}", encoding="utf-8")
    link = source_root / "link.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    request = SandboxRequest(
        IMAGE, "worker", "run", {}, input_files=(link,), source_root=source_root,
        scratch_root=scratch_root, protected_holdout_root=protected_root,
    )
    with pytest.raises(SandboxError, match="symbolic-link"):
        build_oci_command(request, "docker", "container")


def test_input_mount_requires_explicit_disjoint_clean_room_roots(tmp_path: Path) -> None:
    source_root, scratch_root, protected_root = _input_roots(tmp_path)
    source = source_root / "snapshot.json"
    source.write_text("{}", encoding="utf-8")
    with pytest.raises(SandboxError, match="require source, scratch and protected-holdout"):
        build_oci_command(SandboxRequest(IMAGE, "worker", "run", {}, input_files=(source,)),
                          "docker", "container")
    nested_scratch = source_root / "scratch"
    nested_scratch.mkdir()
    nested = SandboxRequest(
        IMAGE, "worker", "run", {}, input_files=(source,), source_root=source_root,
        scratch_root=nested_scratch, protected_holdout_root=protected_root,
    )
    with pytest.raises(SandboxError, match="must be disjoint"):
        build_oci_command(nested, "docker", "container")


def test_input_mount_rejects_protected_and_unrelated_files(tmp_path: Path) -> None:
    source_root, scratch_root, protected_root = _input_roots(tmp_path)
    protected_file = protected_root / "holdout.csv"
    protected_file.write_text("secret", encoding="utf-8")
    unrelated_file = tmp_path / "unrelated.csv"
    unrelated_file.write_text("outside", encoding="utf-8")
    for path in (protected_file, unrelated_file):
        request = SandboxRequest(
            IMAGE, "worker", "run", {}, input_files=(path,), source_root=source_root,
            scratch_root=scratch_root, protected_holdout_root=protected_root,
        )
        with pytest.raises(SandboxError, match="outside the authorized source/scratch scope"):
            build_oci_command(request, "docker", "container")


def test_input_mount_allows_files_only_from_source_or_scratch(tmp_path: Path) -> None:
    source_root, scratch_root, protected_root = _input_roots(tmp_path)
    source_file = source_root / "snapshot.json"
    scratch_file = scratch_root / "notes.json"
    source_file.write_text("{}", encoding="utf-8")
    scratch_file.write_text("{}", encoding="utf-8")
    request = SandboxRequest(
        IMAGE, "worker", "run", {}, input_files=(source_file, scratch_file),
        source_root=source_root, scratch_root=scratch_root,
        protected_holdout_root=protected_root,
    )
    argv = build_oci_command(request, "docker", "container")
    mounts = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "--mount"]
    assert len(mounts) == 2
    assert str(source_file.resolve()) in mounts[0]
    assert str(scratch_file.resolve()) in mounts[1]




def test_runtime_absence_fails_closed_without_unsandboxed_execution(monkeypatch) -> None:
    request = SandboxRequest(IMAGE, "worker", "run", {})
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: None)
    monkeypatch.setattr(
        "financial_brain.research.oci_sandbox.subprocess.Popen",
        lambda *args, **kwargs: pytest.fail("must not launch a host subprocess"),
    )
    with pytest.raises(SandboxError, match="unsandboxed fallback is forbidden"):
        run_sandboxed(request, runtime="missing-oci")


class _FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"") -> None:
        self.stdin = _RecordingInput()
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = 0
        self.argv = None
        self.kwargs = None

    def wait(self, timeout=None):
        return self.returncode


class _RecordingInput(io.BytesIO):
    captured = b""

    def close(self) -> None:
        self.captured = self.getvalue()
        super().close()

def test_runner_executes_only_argv_and_parses_bounded_json(monkeypatch) -> None:
    process = _FakeProcess(b'{"ok":true}\n')
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: "fake-oci")

    def fake_popen(argv, **kwargs):
        process.argv = argv
        process.kwargs = kwargs
        return process

    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.Popen", fake_popen)
    result = run_sandboxed(SandboxRequest(IMAGE, "worker", "run", {"x": 1}), runtime="fake-oci")

    assert result.result == {"ok": True}
    assert process.kwargs["shell"] is False
    assert process.stdin.captured == b'{"x":1}'
    assert process.argv[0] == "fake-oci"


def test_runner_rejects_output_over_limit(monkeypatch) -> None:
    process = _FakeProcess(b"x" * 2048)
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: "fake-oci")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.Popen",
                        lambda *args, **kwargs: process)
    request = SandboxRequest(IMAGE, "worker", "run", {},
                             limits=SandboxLimits(output_bytes=1024))
    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.run",
                        lambda *args, **kwargs: None)
    with pytest.raises(SandboxError, match="output limit"):
        run_sandboxed(request, runtime="fake-oci")


def test_worker_enforces_declared_import_allowlist(monkeypatch) -> None:
    module_name = "financial_brain.research._sandbox_test_worker"
    module = types.ModuleType(module_name)

    def allowed(payload, context):
        return {"value": payload["value"], "inputs": len(context["input_files"])}

    module.execute = allowed
    monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.setattr(sys, "argv", ["worker", "--module", module_name, "--handler", "execute",
                                      "--imports", "financial_brain", "--input-count", "0"])
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"value":7}'))
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)

    assert sandbox_worker._main() == 0
    assert output.getvalue() == '{"inputs":0,"value":7}\n'


def test_worker_rejects_import_outside_allowlist(monkeypatch) -> None:
    module_name = "financial_brain.research._sandbox_test_worker_denied"
    module = types.ModuleType(module_name)

    def denied(payload, context):
        return __import__("os").name

    module.execute = denied
    monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.setattr(sys, "argv", ["worker", "--module", module_name, "--handler", "execute",
                                      "--imports", "financial_brain", "--input-count", "0"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    with pytest.raises(ImportError, match="outside the research import allowlist"):
        sandbox_worker._main()


def test_container_timeouts_are_finite_and_host_subprocess_has_no_shell() -> None:
    request = SandboxRequest(IMAGE, "worker", "run", {},
                             limits=SandboxLimits(wall_seconds=9))
    argv = build_oci_command(request, "docker", "fb-test")
    cpu = next(value for value in argv if value.startswith("--ulimit=cpu="))
    assert cpu == "--ulimit=cpu=9:9"
    assert "--network=none" in argv

