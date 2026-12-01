"""Allowlisted, redacted data boundary for research-agent context payloads.

This is a serialization guardrail, not process isolation. Credentials, arbitrary
object types, unknown fields, and nested structures are rejected fail-closed.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..kernel.batch20f_safety import scan_secrets


class AgentDataBoundaryError(ValueError):
    """Payload is not within the declared finance-feature allowlist."""


_SECRET_KEY = re.compile(r"(?i)(secret|token|password|credential|api[_-]?key|private[_-]?key)")
_SAFE_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REDACT = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|credential|private[_-]?key)\s*[:=]\s*([^\s,;]+)"
)


@dataclass(frozen=True, slots=True)
class FinanceFeatureSchema:
    schema_id: str
    version: int
    allowed_fields: frozenset[str]
    required_fields: frozenset[str]
    max_text_chars: int = 512

    def __post_init__(self) -> None:
        if not isinstance(self.schema_id, str) or not self.schema_id.strip():
            raise AgentDataBoundaryError("schema_id is required")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise AgentDataBoundaryError("schema version must be a positive integer")
        if (not isinstance(self.allowed_fields, frozenset) or not self.allowed_fields
                or any(not isinstance(k, str) or not _SAFE_FIELD.fullmatch(k) for k in self.allowed_fields)):
            raise AgentDataBoundaryError("allowed_fields must be safe snake_case names")
        if (not isinstance(self.required_fields, frozenset)
                or not self.required_fields <= self.allowed_fields):
            raise AgentDataBoundaryError("required_fields must be a subset of allowed_fields")
        if isinstance(self.max_text_chars, bool) or not isinstance(self.max_text_chars, int) or self.max_text_chars < 1:
            raise AgentDataBoundaryError("max_text_chars must be positive")


@dataclass(frozen=True, slots=True)
class SafeAgentPayload:
    schema_id: str
    schema_version: int
    payload: dict[str, str | int | float | bool | None]
    payload_sha256: str
    redacted_fields: tuple[str, ...]


def _safe_value(field: str, value: Any, schema: FinanceFeatureSchema,
                redacted: list[str]) -> str | int | float | bool | None:
    if _SECRET_KEY.search(field):
        redacted.append(field)
        return "[REDACTED]"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        import math
        if not math.isfinite(value):
            raise AgentDataBoundaryError(f"{field} must be finite")
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        if len(value) > schema.max_text_chars:
            raise AgentDataBoundaryError(f"{field} exceeds text length limit")
        if scan_secrets(value) or _SECRET_KEY.search(value):
            redacted.append(field)
            return _REDACT.sub(r"\1=[REDACTED]", value)
        return value
    raise AgentDataBoundaryError(f"{field} has an unsupported or nested value")


def prepare_agent_payload(payload: dict[str, Any], schema: FinanceFeatureSchema) -> SafeAgentPayload:
    """Validate, redact, and deterministically hash one flat approved payload."""
    if not isinstance(schema, FinanceFeatureSchema):
        raise AgentDataBoundaryError("typed feature schema required")
    if not isinstance(payload, dict) or any(not isinstance(k, str) for k in payload):
        raise AgentDataBoundaryError("payload must be a string-keyed dictionary")
    unknown = set(payload) - schema.allowed_fields
    missing = schema.required_fields - set(payload)
    if unknown:
        raise AgentDataBoundaryError(f"unknown payload fields: {sorted(unknown)}")
    if missing:
        raise AgentDataBoundaryError(f"missing required payload fields: {sorted(missing)}")
    redacted: list[str] = []
    clean = {key: _safe_value(key, payload[key], schema, redacted) for key in sorted(payload)}
    encoded = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return SafeAgentPayload(schema.schema_id, schema.version, clean, digest, tuple(sorted(set(redacted))))
