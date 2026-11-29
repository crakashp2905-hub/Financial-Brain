"""Fail-closed OCI sandbox for isolated, bounded research workers.

This is an adapter to a locally provisioned Docker/Podman-compatible OCI runtime.
It never falls back to an unsandboxed subprocess. The configured image must be
immutable (sha256 digest), and only individually declared input files are mounted.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from financial_brain.research.clean_room import authorize_path_access


class SandboxError(RuntimeError):
    """Sandbox setup or execution failed closed."""


_IMAGE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._/:@-]*@)?sha256:[0-9a-f]{64}$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_HANDLER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IMPORT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


@dataclass(frozen=True)
class SandboxLimits:
    cpu_cores: float = 1.0
    memory_bytes: int = 512 * 1024 * 1024
    scratch_bytes: int = 64 * 1024 * 1024
    wall_seconds: int = 30
    pids: int = 32
    payload_bytes: int = 1024 * 1024
    output_bytes: int = 1024 * 1024

    def validate(self) -> None:
        if not 0 < self.cpu_cores <= 8:
            raise SandboxError("cpu_cores must be in (0, 8]")
        for name, value in (("memory_bytes", self.memory_bytes), ("scratch_bytes", self.scratch_bytes),
                            ("wall_seconds", self.wall_seconds), ("pids", self.pids),
                            ("payload_bytes", self.payload_bytes), ("output_bytes", self.output_bytes)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise SandboxError(f"{name} must be an integer")
        if not 64 * 1024 * 1024 <= self.memory_bytes <= 16 * 1024**3:
            raise SandboxError("memory_bytes must be between 64 MiB and 16 GiB")
        if not 1024 * 1024 <= self.scratch_bytes <= 4 * 1024**3:
            raise SandboxError("scratch_bytes must be between 1 MiB and 4 GiB")
        if not 1 <= self.wall_seconds <= 3600:
            raise SandboxError("wall_seconds must be between 1 and 3600")
        if not 1 <= self.pids <= 256:
            raise SandboxError("pids must be between 1 and 256")
        if not 1024 <= self.payload_bytes <= 16 * 1024 * 1024:
            raise SandboxError("payload_bytes must be between 1 KiB and 16 MiB")
        if not 1024 <= self.output_bytes <= 16 * 1024 * 1024:
            raise SandboxError("output_bytes must be between 1 KiB and 16 MiB")


@dataclass(frozen=True)
class SandboxRequest:
    image: str
    module: str
    handler: str
    payload: dict[str, Any]
    input_files: tuple[Path, ...] = ()
    import_allowlist: tuple[str, ...] = ("json", "math", "statistics", "decimal")
    limits: SandboxLimits = SandboxLimits()
    source_root: Path | None = None
    scratch_root: Path | None = None
    protected_holdout_root: Path | None = None


@dataclass(frozen=True)
class SandboxResult:
    status: str
    return_code: int | None
    result: Any = None
    stdout: str = ""
    stderr: str = ""


def _format_size(value: int) -> str:
    return str(value)


def build_oci_command(request: SandboxRequest, runtime: str, container_name: str) -> list[str]:
    """Build an argv-only, no-network OCI invocation for review and deterministic tests."""
    request.limits.validate()
    if not isinstance(request.payload, dict):
        raise SandboxError("worker payload must be a JSON object")
    if not _IMAGE.fullmatch(request.image):
        raise SandboxError("image must be pinned by an immutable sha256 image ID or digest")
    if not _MODULE.fullmatch(request.module) or not _HANDLER.fullmatch(request.handler):
        raise SandboxError("worker module or handler is invalid")
    if (not request.import_allowlist or len(request.import_allowlist) > 128
            or any(not _IMPORT.fullmatch(x) for x in request.import_allowlist)):
        raise SandboxError("import allowlist must contain valid fully qualified module names")
    if len(set(request.import_allowlist)) != len(request.import_allowlist):
        raise SandboxError("import allowlist must be unique")
    if len(request.input_files) > 128:
        raise SandboxError("at most 128 individually allowlisted input files may be mounted")

    source_root: Path | None = None
    scratch_root: Path | None = None
    protected_root: Path | None = None
    if request.input_files:
        scopes = (request.source_root, request.scratch_root, request.protected_holdout_root)
        if any(scope is None for scope in scopes):
            raise SandboxError("input files require source, scratch and protected-holdout scope roots")
        assert request.source_root is not None
        assert request.scratch_root is not None
        assert request.protected_holdout_root is not None
        try:
            source_root = request.source_root.resolve(strict=True)
            scratch_root = request.scratch_root.resolve(strict=True)
            protected_root = request.protected_holdout_root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise SandboxError("all input scope roots must exist and resolve") from exc
        roots = (source_root, scratch_root, protected_root)
        if any(not root.is_dir() for root in roots):
            raise SandboxError("all input scope roots must be directories")
        if any(left == right or left in right.parents or right in left.parents
               for index, left in enumerate(roots) for right in roots[index + 1:]):
            raise SandboxError("source, scratch and protected-holdout roots must be disjoint")
    argv = [runtime, "run", "--interactive", "--rm", "--pull=never", "--name", container_name,
            "--network=none", "--read-only", f"--cpus={request.limits.cpu_cores:g}",
            f"--memory={request.limits.memory_bytes}",
            f"--memory-swap={request.limits.memory_bytes}",
            f"--pids-limit={request.limits.pids}",
            f"--ulimit=cpu={request.limits.wall_seconds}:{request.limits.wall_seconds}",
            "--security-opt=no-new-privileges", "--cap-drop=ALL", "--user=65534:65534",
            "--shm-size=1m",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=1048576,mode=1777",
            f"--tmpfs=/sandbox/scratch:rw,noexec,nosuid,nodev,size={_format_size(request.limits.scratch_bytes)},mode=1777"]
    for index, raw_path in enumerate(request.input_files):
        try:
            if raw_path.is_symlink():
                raise SandboxError("symbolic-link inputs are not permitted")
            path = raw_path.resolve(strict=True)
        except OSError as exc:
            raise SandboxError("each allowlisted input must be an existing file") from exc
        if not path.is_file():
            raise SandboxError("only regular, non-symlink input files may be mounted")
        if any(character in str(path) for character in (",", "\r", "\n")):
            raise SandboxError("input path contains an unsupported OCI mount delimiter")
        if source_root is None or scratch_root is None or protected_root is None:
            raise SandboxError("input files require source, scratch and protected-holdout scope roots")
        if not authorize_path_access(
            operation="READ", path=path, source_root=source_root,
            scratch_root=scratch_root, protected_holdout_root=protected_root,
        ):
            raise SandboxError("input file is outside the authorized source/scratch scope")
        destination = f"/sandbox/inputs/{index}"
        # Use the long mount form so host paths are a distinct argv value, never shell text.
        mount = f"type=bind,source={path},destination={destination},readonly"
        argv.extend(["--mount", mount])
    argv.extend(["--entrypoint=/usr/local/bin/python", request.image,
                 "-I", "/opt/financial-brain-sandbox/sandbox_worker.py",
                 "--module", request.module, "--handler", request.handler,
                 "--imports", ",".join(request.import_allowlist),
                 "--input-count", str(len(request.input_files))])
    return argv


def _read_bounded(pipe, limit: int, sink: list[bytes], overflow: threading.Event) -> None:
    count = 0
    while True:
        chunk = pipe.read(8192)
        if not chunk:
            break
        remaining = max(0, limit - count)
        if remaining:
            sink.append(chunk[:remaining])
        count += len(chunk)
        if count > limit:
            overflow.set()
    pipe.close()


def run_sandboxed(request: SandboxRequest, *, runtime: str = "docker") -> SandboxResult:
    """Run one allowlisted research handler in a strictly bounded OCI child.

    Runtime/image absence, policy errors, timeout, oversized output, and nonzero
    worker exit all fail closed. The container exposes no host sockets or data
    except individually mounted read-only input files and bounded ephemeral scratch.
    """
    executable = shutil.which(runtime)
    if not executable:
        raise SandboxError(f"OCI runtime {runtime!r} is not installed; unsandboxed fallback is forbidden")
    container_name = f"fb-research-{uuid.uuid4().hex}"
    argv = build_oci_command(request, executable, container_name)
    payload = json.dumps(request.payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > request.limits.payload_bytes:
        raise SandboxError("worker payload exceeds the configured payload limit")
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, shell=False)
    except OSError as exc:
        raise SandboxError("could not start OCI runtime") from exc
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    out: list[bytes] = []
    err: list[bytes] = []
    overflow = threading.Event()
    readers = [threading.Thread(target=_read_bounded,
                                args=(process.stdout, request.limits.output_bytes, out, overflow),
                                daemon=True),
               threading.Thread(target=_read_bounded,
                                args=(process.stderr, request.limits.output_bytes, err, overflow),
                                daemon=True)]
    for reader in readers:
        reader.start()
    try:
        process.stdin.write(payload)
        process.stdin.close()
        process.wait(timeout=request.limits.wall_seconds)
    except (BrokenPipeError, OSError):
        process.wait(timeout=2)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.wait(timeout=5)
        subprocess.run([executable, "stop", "--time", "0", container_name],
                       capture_output=True, timeout=5, check=False, shell=False)
        raise SandboxError("sandbox worker exceeded wall-clock limit") from exc
    finally:
        for reader in readers:
            reader.join(timeout=5)
    if overflow.is_set():
        subprocess.run([executable, "stop", "--time", "0", container_name],
                       capture_output=True, timeout=5, check=False, shell=False)
        raise SandboxError("sandbox worker exceeded output limit")
    stdout = b"".join(out).decode("utf-8", errors="replace")
    stderr = b"".join(err).decode("utf-8", errors="replace")
    if process.returncode != 0:
        raise SandboxError(f"sandbox worker failed with exit code {process.returncode}: {stderr[-1000:]}")
    try:
        result = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SandboxError("sandbox worker returned invalid JSON") from exc
    return SandboxResult("COMPLETED", process.returncode, result, stdout, stderr)


__all__ = ["SandboxError", "SandboxLimits", "SandboxRequest", "SandboxResult",
           "build_oci_command", "run_sandboxed"]
