from __future__ import annotations

from datetime import datetime, timezone

import pytest

from financial_brain.agents.data_boundary import (
    AgentDataBoundaryError,
    FinanceFeatureSchema,
    prepare_agent_payload,
)


SCHEMA = FinanceFeatureSchema(
    "market-feature-v1", 1,
    frozenset({"symbol", "close", "observed_at", "credential"}),
    frozenset({"symbol", "close", "observed_at"}),
)


def test_allowlisted_market_fields_are_deterministically_serialized():
    observed = datetime(2026, 12, 1, tzinfo=timezone.utc)
    result = prepare_agent_payload({"symbol": "NIFTY", "close": 22100.5, "observed_at": observed}, SCHEMA)
    assert result.payload == {"close": 22100.5, "observed_at": "2026-12-01T00:00:00+00:00", "symbol": "NIFTY"}
    assert len(result.payload_sha256) == 64
    assert result.redacted_fields == ()


def test_unknown_or_missing_fields_fail_closed():
    with pytest.raises(AgentDataBoundaryError, match="unknown"):
        prepare_agent_payload({"symbol": "NIFTY", "close": 10, "observed_at": "now", "holdings": "x"}, SCHEMA)
    with pytest.raises(AgentDataBoundaryError, match="missing"):
        prepare_agent_payload({"symbol": "NIFTY"}, SCHEMA)


def test_secret_fields_and_detected_secret_values_are_redacted():
    result = prepare_agent_payload(
        {"symbol": "NIFTY", "close": 10, "observed_at": "api_key=abcdefgh1234", "credential": "private"},
        SCHEMA,
    )
    assert result.payload["credential"] == "[REDACTED]"
    assert "abcdefgh1234" not in str(result.payload)
    assert result.redacted_fields == ("credential", "observed_at")


@pytest.mark.parametrize("value", [[1, 2], {"nested": "value"}, object(), float("nan")])
def test_nested_unsupported_and_nonfinite_values_fail_closed(value):
    with pytest.raises(AgentDataBoundaryError):
        prepare_agent_payload({"symbol": "NIFTY", "close": value, "observed_at": "today"}, SCHEMA)


def test_schema_rejects_malformed_field_names_and_redacts_secret_fields():
    schema = FinanceFeatureSchema("x", 1, frozenset({"api_key"}), frozenset())
    assert prepare_agent_payload({"api_key": "secret"}, schema).payload["api_key"] == "[REDACTED]"
    with pytest.raises(AgentDataBoundaryError):
        FinanceFeatureSchema("x", 1, frozenset({"Bad Field"}), frozenset())
