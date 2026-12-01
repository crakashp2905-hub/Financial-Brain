from pathlib import Path
import hashlib

from financial_brain.forward_edge.fidelity_manifest import (
    build_simulator_fidelity_manifest,
    verify_simulator_fidelity_manifest,
)


ROOT = Path(__file__).resolve().parents[1]


def test_manifest_classifies_each_execution_assumption_and_keeps_calibration_empty():
    manifest = build_simulator_fidelity_manifest(ROOT)

    assert manifest["schema"] == "fb.simulator-fidelity-manifest.v1"
    assert manifest["calibrated_assumptions"] == []
    assert manifest["calibrated_assumption_count"] == 0
    assert manifest["classification_counts"] == {
        "CALIBRATED": 0,
        "CONSERVATIVE": 3,
        "OBSERVED": 2,
        "WHOLLY_SYNTHETIC": 4,
    }
    assert len({row["id"] for row in manifest["entries"]}) == len(manifest["entries"])
    assert all(row["limitations"] and row["evidence_sources"] for row in manifest["entries"])


def test_published_manifest_is_reproducible():
    path = ROOT / "docs/edge-program/simulator-fidelity-manifest.v1.json"
    manifest = build_simulator_fidelity_manifest(ROOT)
    assert verify_simulator_fidelity_manifest(path, ROOT) == manifest["manifest_sha256"]


def test_source_hashes_use_canonical_lf_bytes_on_windows_and_unix():
    manifest = build_simulator_fidelity_manifest(ROOT)
    for relative, expected in manifest["evidence_source_sha256"].items():
        source = (ROOT / relative).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(source).hexdigest() == expected
