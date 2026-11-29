from __future__ import annotations

import json
from pathlib import Path

import pytest

from financial_brain.cli import main


def test_cli_rejects_protected_input_before_starting_oci(tmp_path: Path, monkeypatch, capsys) -> None:
    roots = {name: tmp_path / name for name in ("source", "scratch", "protected")}
    for root in roots.values():
        root.mkdir()
    secret = roots["protected"] / "holdout.csv"
    secret.write_text("sealed", encoding="utf-8")
    request = tmp_path / "sandbox-request.json"
    request.write_text(json.dumps({
        "image": "registry.example/worker@sha256:" + "a" * 64,
        "module": "worker", "handler": "evaluate", "payload": {},
        "input_files": [str(secret)],
        "input_scope": {
            "source_root": str(roots["source"]),
            "scratch_root": str(roots["scratch"]),
            "protected_holdout_root": str(roots["protected"]),
        },
    }), encoding="utf-8")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: "fake-oci")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.Popen",
                        lambda *args, **kwargs: pytest.fail("denied holdout input must not start OCI"))

    assert main(["research-sandbox", "run", "--request", str(request), "--runtime", "fake-oci"]) == 2
    assert "outside the authorized source/scratch scope" in capsys.readouterr().err


def test_cli_requires_explicit_scope_for_any_mounted_input(tmp_path: Path, monkeypatch, capsys) -> None:
    source = tmp_path / "snapshot.json"
    source.write_text("{}", encoding="utf-8")
    request = tmp_path / "sandbox-request.json"
    request.write_text(json.dumps({
        "image": "registry.example/worker@sha256:" + "a" * 64,
        "module": "worker", "handler": "evaluate", "payload": {},
        "input_files": [str(source)],
    }), encoding="utf-8")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.shutil.which", lambda _: "fake-oci")
    monkeypatch.setattr("financial_brain.research.oci_sandbox.subprocess.Popen",
                        lambda *args, **kwargs: pytest.fail("missing scope must not start OCI"))

    assert main(["research-sandbox", "run", "--request", str(request), "--runtime", "fake-oci"]) == 2
    assert "require source, scratch and protected-holdout scope roots" in capsys.readouterr().err
