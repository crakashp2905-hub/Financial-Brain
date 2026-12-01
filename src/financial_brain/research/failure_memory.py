"""Append-only research failure memory with exact-variant-only penalties.

Historical imports may be evidence-limited. Such records retain their provenance and limits;
they can guide discovery but do not prove a repeat is economically invalid or a family is closed.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


class FailureMemoryError(ValueError):
    """Invalid failure record or corrupted hash chain."""


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise FailureMemoryError(f"{field} must be lowercase SHA-256")


def exact_variant_sha256(family: str, variant: dict[str, Any]) -> str:
    """Hash the canonical family and full behavior-defining variant parameters."""
    if not family.strip() or not isinstance(variant, dict) or not variant:
        raise FailureMemoryError("family and non-empty variant parameters are required")
    body = json.dumps({"family": family, "variant": variant}, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class FailureRecord:
    record_id: str
    family: str
    variant_sha256: str
    mechanism_sha256: str
    reason_code: str
    reason: str
    result_sha256: str
    source_sha256: str
    recorded_at: datetime
    evidence_quality: str = "DIRECT"
    usable_for_repeat_penalty: bool = True
    details: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.record_id.strip() or not self.family.strip() or not self.reason.strip():
            raise FailureMemoryError("record ID, family, and explanatory reason are required")
        for field in ("variant_sha256", "mechanism_sha256", "result_sha256", "source_sha256"):
            _sha(getattr(self, field), field)
        if self.evidence_quality not in {"DIRECT", "SUMMARY_ONLY", "INCOMPLETE"}:
            raise FailureMemoryError("unsupported evidence quality")
        if self.usable_for_repeat_penalty and self.evidence_quality != "DIRECT":
            raise FailureMemoryError("only direct, variant-specific evidence may penalize repeats")
        if self.recorded_at.tzinfo is None or self.recorded_at.utcoffset() is None:
            raise FailureMemoryError("record timestamp must be timezone-aware")
        json.dumps(self.details or {}, sort_keys=True, allow_nan=False)

    def body(self) -> dict[str, Any]:
        return {
            "schema": "fb.research_failure_memory.v1", "record_id": self.record_id,
            "family": self.family, "variant_sha256": self.variant_sha256,
            "mechanism_sha256": self.mechanism_sha256, "reason_code": self.reason_code,
            "reason": self.reason, "result_sha256": self.result_sha256,
            "source_sha256": self.source_sha256,
            "recorded_at_utc": self.recorded_at.astimezone(timezone.utc).isoformat(),
            "evidence_quality": self.evidence_quality,
            "usable_for_repeat_penalty": self.usable_for_repeat_penalty,
            "details": self.details or {},
        }


class FailureMemory:
    """SQLite event log with a global SHA-256 chain and exact semantic repeat penalties."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS failures (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id TEXT UNIQUE NOT NULL,
            variant_sha256 TEXT NOT NULL,
            body_json TEXT NOT NULL,
            previous_hash TEXT NOT NULL,
            event_hash TEXT NOT NULL UNIQUE)""")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> FailureMemory:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def record(self, item: FailureRecord) -> str:
        body = json.dumps(item.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        previous_row = self._con.execute(
            "SELECT event_hash FROM failures ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = previous_row[0] if previous_row else GENESIS
        digest = hashlib.sha256((previous + body).encode()).hexdigest()
        try:
            self._con.execute("INSERT INTO failures(record_id,variant_sha256,body_json,previous_hash,event_hash) "
                              "VALUES(?,?,?,?,?)", (item.record_id, item.variant_sha256, body, previous, digest))
        except sqlite3.IntegrityError as exc:
            raise FailureMemoryError("failure record IDs must be unique") from exc
        return digest

    def penalty(self, variant_sha256: str) -> float:
        """Return 1/(1+n) for n direct failures of this exact variant; novel variants get 1."""
        _sha(variant_sha256, "variant hash")
        count = self._con.execute(
            "SELECT count(*) FROM failures WHERE variant_sha256=? AND "
            "json_extract(body_json,'$.usable_for_repeat_penalty')=1", (variant_sha256,)
        ).fetchone()[0]
        return 1.0 / (1.0 + count)

    def adjust_priority(self, raw_priority: float, variant_sha256: str) -> float:
        """Apply the exact-repeat factor to an acquisition score, leaving novel variants intact."""
        import math

        if isinstance(raw_priority, bool) or not isinstance(raw_priority, (int, float)) \
                or not math.isfinite(raw_priority) or raw_priority < 0:
            raise FailureMemoryError("raw priority must be finite and non-negative")
        return float(raw_priority) * self.penalty(variant_sha256)

    def reasons(self, variant_sha256: str) -> list[dict[str, Any]]:
        _sha(variant_sha256, "variant hash")
        rows = self._con.execute("SELECT body_json FROM failures WHERE variant_sha256=? ORDER BY sequence",
                                 (variant_sha256,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def audit(self) -> bool:
        previous = GENESIS
        rows = self._con.execute("SELECT body_json,previous_hash,event_hash FROM failures ORDER BY sequence").fetchall()
        for body, stored_previous, stored_hash in rows:
            digest = hashlib.sha256((previous + body).encode()).hexdigest()
            if stored_previous != previous or stored_hash != digest:
                return False
            previous = digest
        return True


def import_four_node_grid(grid_path: Path | str, db_path: Path | str, *, recorded_at: datetime) -> int:
    """Import all 128 preserved v1 variants without presenting contaminated TEST as validation."""
    path = Path(grid_path)
    raw = path.read_bytes()
    artifact = json.loads(raw)
    variants = artifact.get("variants")
    if not isinstance(variants, list) or len(variants) != 128:
        raise FailureMemoryError("Four-Node v1 import requires the complete 128-variant grid")
    source_hash = hashlib.sha256(raw).hexdigest()
    with FailureMemory(db_path) as memory:
        memory._con.execute("BEGIN IMMEDIATE")
        try:
            for row in variants:
                code, choices = row.get("code"), row.get("choices")
                discovery, validation = row.get("DISCOVERY"), row.get("VALIDATION")
                if not isinstance(code, str) or not isinstance(choices, dict):
                    raise FailureMemoryError("grid contains a malformed variant identity")
                if (not isinstance(discovery, dict) or not isinstance(validation, dict)
                        or discovery.get("mean_net_bps", 0) >= 0
                        or validation.get("mean_net_bps", 0) >= 0):
                    raise FailureMemoryError(f"{code} is not a failed discovery/validation variant")
                variant_hash = exact_variant_sha256("four_node_india_v1", choices)
                mechanism_hash = hashlib.sha256(json.dumps(
                    {"family": "four_node_india_v1", "choices": choices}, sort_keys=True,
                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                memory.record(FailureRecord(
                    record_id=f"four-node-v1:{code}", family="four_node_india_v1",
                    variant_sha256=variant_hash, mechanism_sha256=mechanism_hash,
                    reason_code="NEGATIVE_AFTER_COSTS",
                    reason=("Discovery and validation net expectancy are both negative under the recorded "
                            "14 bps round-trip cost assumption."),
                    result_sha256=source_hash, source_sha256=source_hash, recorded_at=recorded_at,
                    details={"variant_code": code, "choices": choices,
                             "discovery": discovery, "validation": validation,
                             "test_period_status": "CONTAMINATED_EXPLORATORY_ONLY",
                             "original_npz_inputs_present": False,
                             "family_failure_context": "The report attributes failure to gross edge below costs; "
                             "variant-specific gross decomposition is not available."},
                ))
            if not memory.audit():
                raise FailureMemoryError("failure memory hash-chain audit failed after import")
            memory._con.execute("COMMIT")
        except Exception:
            memory._con.execute("ROLLBACK")
            raise
    return len(variants)


__all__ = ["FailureMemory", "FailureMemoryError", "FailureRecord", "exact_variant_sha256",
           "import_four_node_grid"]
