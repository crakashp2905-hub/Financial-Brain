from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from financial_brain.forward_edge.fidelity_manifest import (
    build_simulator_fidelity_manifest,
    verify_simulator_fidelity_manifest,
)


OUTPUT = ROOT / "docs/edge-program/simulator-fidelity-manifest.v1.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build or verify the simulator fidelity manifest")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        digest = verify_simulator_fidelity_manifest(OUTPUT, ROOT)
        print(f"simulator fidelity manifest verified: sha256={digest}")
        return 0
    manifest = build_simulator_fidelity_manifest(ROOT)
    OUTPUT.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)} sha256={manifest['manifest_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
