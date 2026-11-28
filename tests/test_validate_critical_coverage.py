from __future__ import annotations

from pathlib import Path

from scripts.validate_critical_coverage import validate_coverage


def _xml(entries: str) -> str:
    return f'<coverage><packages><package><classes>{entries}</classes></package></packages></coverage>'


def _class(path: str, covered: int, valid: int) -> str:
    return (f'<class filename="{path}" lines-covered="{covered}" '
            f'lines-valid="{valid}" />')


def test_validator_accepts_all_required_modules_at_or_above_their_floors(tmp_path: Path) -> None:
    entries = _class("src/financial_brain/__init__.py", 0, 0) + "".join(
        _class(path, 9, 10) for path in (
        "src/financial_brain/risk/exposure.py", "src/financial_brain/risk/stress.py"))
    report = tmp_path / "coverage.xml"
    report.write_text(_xml(entries), encoding="utf-8")
    assert validate_coverage(report, {
        "src/financial_brain/risk/exposure.py": 85.0,
        "src/financial_brain/risk/stress.py": 80.0,
    }) == []


def test_validator_rejects_missing_modules_and_below_floor_coverage(tmp_path: Path) -> None:
    report = tmp_path / "coverage.xml"
    report.write_text(_xml(_class("src/financial_brain/risk/exposure.py", 8, 10)),
                      encoding="utf-8")
    errors = validate_coverage(report, {
        "src/financial_brain/risk/exposure.py": 85.0,
        "src/financial_brain/risk/stress.py": 80.0,
    })
    assert errors == [
        "src/financial_brain/risk/exposure.py: 80.0% is below the 85.0% floor",
        "missing required critical module src/financial_brain/risk/stress.py",
    ]


def test_validator_fails_closed_for_unreadable_xml_and_invalid_counts(tmp_path: Path) -> None:
    missing = tmp_path / "missing.xml"
    assert "cannot read coverage XML" in validate_coverage(missing)[0]
    report = tmp_path / "coverage.xml"
    report.write_text(_xml(_class("src/financial_brain/risk/stress.py", 11, 10)),
                      encoding="utf-8")
    assert "invalid coverage counts" in validate_coverage(
        report, {"src/financial_brain/risk/stress.py": 80.0})[0]
