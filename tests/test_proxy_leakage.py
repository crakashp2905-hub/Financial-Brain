from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.features.proxy_leakage import (
    ProxyLeakageError,
    ProxyLeakageUse,
    audit_proxy_leakage,
)


DECISION = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
HASH = "a" * 64


def use(mechanism="CONSTITUENT_VINTAGE", **changes):
    base = ProxyLeakageUse(
        "audit-1", "index-breadth", mechanism, DECISION,
        source_available_at=DECISION - timedelta(minutes=1),
        feature_timestamp=DECISION - timedelta(minutes=2),
        source_vintage_at=DECISION - timedelta(days=10),
        source_id="nse-membership-snapshot", source_sha256=HASH,
    )
    return replace(base, **changes)


def test_known_point_in_time_constituent_vintage_is_clear():
    result = audit_proxy_leakage(use())
    assert result["status"] == "CLEAR"
    assert result["leakage_findings"] == []
    assert result["evidence_gaps"] == []


@pytest.mark.parametrize("changes, finding", [
    ({"uses_revised_constituents": True}, "REVISED_CONSTITUENT_MEMBERSHIP_USED"),
    ({"source_vintage_at": DECISION + timedelta(seconds=1)}, "CONSTITUENT_VINTAGE_AFTER_DECISION"),
    ({"source_available_at": DECISION + timedelta(seconds=1)}, "SOURCE_UNAVAILABLE_AT_DECISION"),
    ({"feature_timestamp": DECISION + timedelta(seconds=1)}, "FEATURE_TIMESTAMP_AFTER_DECISION"),
])
def test_constituent_audit_flags_future_or_revised_inputs(changes, finding):
    result = audit_proxy_leakage(use(**changes))
    assert result["status"] == "LEAKAGE"
    assert finding in result["leakage_findings"]


def test_published_event_requires_actual_publication_and_never_backdates_feature():
    published = DECISION - timedelta(minutes=5)
    valid = use(
        "PUBLISHED_EVENT", publication_at=published,
        source_available_at=DECISION - timedelta(minutes=4),
        feature_timestamp=published,
    )
    assert audit_proxy_leakage(valid)["status"] == "CLEAR"
    backdated = audit_proxy_leakage(replace(valid, feature_timestamp=published - timedelta(days=30)))
    assert "EVENT_FEATURE_BACKDATED_BEFORE_PUBLICATION" in backdated["leakage_findings"]
    future = audit_proxy_leakage(replace(valid, publication_at=DECISION + timedelta(seconds=1)))
    assert "EVENT_NOT_PUBLISHED_AT_DECISION" in future["leakage_findings"]


def test_event_data_claimed_available_before_publication_is_flagged():
    result = audit_proxy_leakage(use(
        "PUBLISHED_EVENT", publication_at=DECISION - timedelta(minutes=2),
        source_available_at=DECISION - timedelta(minutes=3),
    ))
    assert result["status"] == "LEAKAGE"
    assert "SOURCE_AVAILABLE_BEFORE_EVENT_PUBLICATION" in result["leakage_findings"]


def test_split_or_total_return_adjustment_needs_action_lineage_and_availability():
    adjusted = use(
        "CORPORATE_ACTION", adjustment_basis="TOTAL_RETURN",
        action_effective_at=DECISION - timedelta(days=5),
        action_available_at=DECISION - timedelta(days=6),
        action_source_id="nse:corporate-action-1", action_source_sha256="b" * 64,
    )
    assert audit_proxy_leakage(adjusted)["status"] == "CLEAR"
    future = audit_proxy_leakage(replace(adjusted, uses_future_adjustment_factor=True))
    assert "FUTURE_CORPORATE_ACTION_FACTOR_USED" in future["leakage_findings"]
    unavailable = audit_proxy_leakage(replace(
        adjusted, action_available_at=DECISION + timedelta(seconds=1)))
    assert "CORPORATE_ACTION_UNAVAILABLE_AT_DECISION" in unavailable["leakage_findings"]


def test_raw_price_basis_does_not_require_action_adjustment_proof():
    result = audit_proxy_leakage(use("CORPORATE_ACTION", adjustment_basis="RAW"))
    assert result["status"] == "CLEAR"


def test_missing_evidence_is_indeterminate_never_a_clear_pass():
    result = audit_proxy_leakage(use(
        "CONSTITUENT_VINTAGE", source_vintage_at=None, source_id=None, source_sha256=None,
    ))
    assert result["status"] == "INDETERMINATE"
    assert "MISSING_CONSTITUENT_VINTAGE_CLOCK" in result["evidence_gaps"]
    assert "MISSING_SOURCE_ID_OR_HASH" in result["evidence_gaps"]


def test_audit_rejects_malformed_timestamp_and_source_hash():
    with pytest.raises(ProxyLeakageError, match="timezone-aware"):
        use(decision_at=datetime(2026, 11, 29, 10))
    with pytest.raises(ProxyLeakageError, match="SHA-256"):
        use(source_sha256="not-a-hash")
