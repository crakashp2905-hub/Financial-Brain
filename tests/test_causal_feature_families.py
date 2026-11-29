from __future__ import annotations

import hashlib
from pathlib import Path

from financial_brain.features.families import build_causal_feature_families


EXPECTED_FAMILIES = {
    "price_return", "volatility", "range", "trend", "volume_participation",
    "gap", "session_vwap", "breadth", "liquidity",
}


def test_all_requested_families_have_distinct_versioned_definitions() -> None:
    families = build_causal_feature_families()

    assert {family.family_id for family in families} == EXPECTED_FAMILIES
    assert len({family.definition.feature_id for family in families}) == len(EXPECTED_FAMILIES)
    assert all(family.definition.formula_sha256 for family in families)
    assert all(family.definition.identity_sha256 for family in families)
    assert all(family.output_fields and family.implementation_refs and family.test_refs
               for family in families)


def test_family_code_refs_are_hash_bound_and_leakage_tests_resolve() -> None:
    root = Path(__file__).resolve().parents[1]
    families = build_causal_feature_families(root)

    for family in families:
        for relative, expected_hash in family.implementation_sha256:
            source = root / relative
            actual = hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            assert actual == expected_hash
        for reference in family.test_refs:
            test_path, test_id = reference.split("::", 1)
            assert f"def {test_id}(" in (root / test_path).read_text(encoding="utf-8")


def test_minute_based_families_disclose_missing_provider_availability_clocks() -> None:
    by_id = {family.family_id: family for family in build_causal_feature_families()}

    for family_id in ("range", "volume_participation", "gap", "session_vwap", "breadth", "liquidity"):
        family = by_id[family_id]
        assert family.point_in_time_status == "HISTORICAL_FORMULA_TESTED"
        assert family.gaps
    minute_family = by_id["gap"]
    assert any(item.available_time_field == "availability_timestamp_missing"
               for item in minute_family.definition.inputs)


def test_family_snapshots_include_formula_and_source_lineage() -> None:
    family = next(item for item in build_causal_feature_families() if item.family_id == "session_vwap")

    snapshot = family.as_dict()

    definition_snapshot = snapshot["definition"]
    output_fields = snapshot["output_fields"]
    assert isinstance(definition_snapshot, dict)
    assert isinstance(output_fields, list)
    assert definition_snapshot["formula_sha256"] == family.definition.formula_sha256
    assert snapshot["implementation_sha256"]
    assert "vwap_dev" in output_fields
