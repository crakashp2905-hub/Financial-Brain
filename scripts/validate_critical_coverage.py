"""Enforce per-module coverage floors for code that makes financial decisions."""
from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


MINIMUMS: dict[str, float] = {
    "src/financial_brain/decisions/net_alpha.py": 90.0,
    "src/financial_brain/evaluation/champion.py": 85.0,
    "src/financial_brain/evaluation/prospective.py": 80.0,
    "src/financial_brain/execution/oms/engine.py": 70.0,
    "src/financial_brain/execution/oms/evidence.py": 80.0,
    "src/financial_brain/execution/oms/journal.py": 90.0,
    "src/financial_brain/execution/oms/killswitch.py": 85.0,
    "src/financial_brain/execution/oms/oco.py": 85.0,
    "src/financial_brain/execution/oms/risk_gate.py": 80.0,
    "src/financial_brain/execution/oms/shortfall.py": 70.0,
    "src/financial_brain/risk/allocator.py": 85.0,
    "src/financial_brain/risk/exposure.py": 85.0,
    "src/financial_brain/risk/killswitch.py": 90.0,
    "src/financial_brain/risk/limits.py": 80.0,
    "src/financial_brain/risk/sizing.py": 85.0,
    "src/financial_brain/risk/stress.py": 80.0,
}


def _normalise(path: str) -> str:
    return path.replace("\\", "/").lstrip("./").casefold()


def validate_coverage(path: Path, minimums: dict[str, float] = MINIMUMS) -> list[str]:
    """Return actionable failures for missing, malformed, or below-floor modules."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        return [f"cannot read coverage XML {path}: {exc}"]

    required = {_normalise(module) for module in minimums}
    found: dict[str, tuple[int, int]] = {}
    for node in root.iter("class"):
        filename = node.get("filename")
        if not filename or _normalise(filename) not in required:
            continue
        lines = node.findall("./lines/line")
        if not lines:
            return [f"no executable lines in critical coverage entry {filename!r}"]
        try:
            hits = [int(line.get("hits", "")) for line in lines]
        except ValueError:
            return [f"invalid line-hit count in coverage entry {filename!r}"]
        if any(hit < 0 for hit in hits):
            return [f"invalid line-hit count in coverage entry {filename!r}"]
        valid_i = len(hits)
        covered_i = sum(hit > 0 for hit in hits)
        found[_normalise(filename)] = (covered_i, valid_i)

    errors = []
    for module, floor in sorted(minimums.items()):
        key = _normalise(module)
        counts = found.get(key)
        if counts is None:
            errors.append(f"missing required critical module {module}")
            continue
        covered, valid = counts
        percent = 100.0 * covered / valid
        if percent + 1e-9 < floor:
            errors.append(f"{module}: {percent:.1f}% is below the {floor:.1f}% floor")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("coverage_xml", nargs="?", type=Path, default=Path("coverage.xml"))
    args = parser.parse_args(argv)
    errors = validate_coverage(args.coverage_xml)
    if errors:
        print("Critical financial-invariant coverage failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Critical financial-invariant coverage passed for {len(MINIMUMS)} modules.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
