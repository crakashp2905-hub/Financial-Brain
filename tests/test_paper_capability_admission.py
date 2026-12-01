from datetime import date

import pytest

from financial_brain.forward_edge.data_permissions import DataPermission, DataUse, PermissionStatus
from financial_brain.paper.capabilities import require
from financial_brain.paper.capability_admission import (
    CapabilityStatus,
    DataRequirement,
    InstrumentCapabilityEvidence,
    evaluate_paper_admission,
)


DAY = date(2026, 12, 1)


def _permission(*, status=PermissionStatus.USE_ALLOWED, through=None):
    return DataPermission("KITE", DataUse.PAPER_SIMULATION, status,
                          date(2026, 1, 1) if status is PermissionStatus.USE_ALLOWED else None,
                          through, "permission-review.json", "reviewer")


def _evidence(*, status=CapabilityStatus.VERIFIED, through=None):
    return InstrumentCapabilityEvidence(
        "NSE:ABC", "OHLCV", "KITE", "a" * 64, "instrument-master.json#ABC", status,
        date(2026, 1, 1) if status is CapabilityStatus.VERIFIED else None,
        through, "reviewer" if status is CapabilityStatus.VERIFIED else None,
    )


def _evaluate(*, permission=None, evidence=None, requirements=None):
    return evaluate_paper_admission(
        strategy=require("portfolio_rebalance"),
        requirements=(requirements if requirements is not None else
                      (DataRequirement("OHLCV", "KITE", DataUse.PAPER_SIMULATION),)),
        instrument_ids=("NSE:ABC",), on=DAY,
        permissions=(permission if permission is not None else _permission(),),
        capabilities=(evidence if evidence is not None else _evidence(),),
    )


def test_paper_capability_is_admitted_only_with_permission_and_instrument_support():
    result = _evaluate()
    assert result.admitted
    assert result.reasons == ()
    assert len(result.evidence_sha256) == 64


def test_omitted_strategy_data_requirement_blocks_admission():
    result = _evaluate(requirements=())
    assert not result.admitted
    assert "REQUIREMENT_MISSING:OHLCV" in result.reasons


def test_unknown_rights_and_expired_permission_block_admission():
    unknown = _evaluate(permission=_permission(status=PermissionStatus.UNKNOWN_RIGHTS))
    expired = _evaluate(permission=_permission(through=date(2026, 11, 30)))
    assert any(reason.startswith("PERMISSION_NOT_ALLOWED:") for reason in unknown.reasons)
    assert any(reason.startswith("PERMISSION_NOT_ALLOWED:") for reason in expired.reasons)


def test_missing_or_expired_instrument_capability_blocks_admission():
    missing = evaluate_paper_admission(
        strategy=require("portfolio_rebalance"),
        requirements=(DataRequirement("OHLCV", "KITE", DataUse.PAPER_SIMULATION),),
        instrument_ids=("NSE:ABC",), on=DAY, permissions=(_permission(),), capabilities=(),
    )
    expired = _evaluate(evidence=_evidence(through=date(2026, 11, 30)))
    assert any(reason.startswith("CAPABILITY_MISSING_OR_AMBIGUOUS:") for reason in missing.reasons)
    assert any(reason.startswith("CAPABILITY_NOT_VERIFIED_OR_EXPIRED:") for reason in expired.reasons)


def test_conflicting_duplicate_rights_or_capabilities_fail_closed():
    permission = _permission()
    evidence = _evidence()
    duplicate_permissions = evaluate_paper_admission(
        strategy=require("portfolio_rebalance"),
        requirements=(DataRequirement("OHLCV", "KITE", DataUse.PAPER_SIMULATION),),
        instrument_ids=("NSE:ABC",), on=DAY,
        permissions=(permission, permission), capabilities=(evidence,),
    )
    duplicate_evidence = evaluate_paper_admission(
        strategy=require("portfolio_rebalance"),
        requirements=(DataRequirement("OHLCV", "KITE", DataUse.PAPER_SIMULATION),),
        instrument_ids=("NSE:ABC",), on=DAY, permissions=(permission,),
        capabilities=(evidence, evidence),
    )
    assert any(reason.startswith("PERMISSION_MISSING_OR_AMBIGUOUS:")
               for reason in duplicate_permissions.reasons)
    assert any(reason.startswith("CAPABILITY_MISSING_OR_AMBIGUOUS:")
               for reason in duplicate_evidence.reasons)


def test_evidence_digest_changes_when_permission_or_instrument_changes():
    baseline = _evaluate()
    other_permission = DataPermission("OTHER", DataUse.PAPER_SIMULATION,
                                      PermissionStatus.UNKNOWN_RIGHTS, None, None,
                                      "other-review.json", None)
    changed = evaluate_paper_admission(
        strategy=require("portfolio_rebalance"),
        requirements=(DataRequirement("OHLCV", "KITE", DataUse.PAPER_SIMULATION),),
        instrument_ids=("NSE:ABC", "NSE:XYZ"), on=DAY,
        permissions=(_permission(), other_permission), capabilities=(_evidence(),),
    )
    assert baseline.evidence_sha256 != changed.evidence_sha256


def test_untyped_use_and_capability_status_are_rejected():
    with pytest.raises(ValueError, match="use must be a DataUse"):
        DataRequirement("OHLCV", "KITE", "PAPER_SIMULATION")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="status must be a CapabilityStatus"):
        InstrumentCapabilityEvidence(
            "NSE:ABC", "OHLCV", "KITE", "a" * 64, "instrument-master.json#ABC",
            "VERIFIED", date(2026, 1, 1), None, "reviewer",  # type: ignore[arg-type]
        )


def test_capability_evidence_json_round_trips_with_a_closed_field_set():
    evidence = _evidence()
    assert InstrumentCapabilityEvidence.from_dict(evidence.as_dict()) == evidence
    invalid = evidence.as_dict()
    invalid["unreviewed_override"] = "yes"
    with pytest.raises(ValueError, match="missing or unknown fields"):
        InstrumentCapabilityEvidence.from_dict(invalid)
    invalid = evidence.as_dict()
    invalid["instrument_id"] = 17
    with pytest.raises(ValueError, match="instrument_id must be a string"):
        InstrumentCapabilityEvidence.from_dict(invalid)
