"""Import historical failed trial summaries without inventing exact strategy variants."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .failure_memory import FailureMemory, FailureMemoryError, FailureRecord, exact_variant_sha256


class HistoricalPostmortemError(ValueError):
    """The historical failure ledger is malformed or conflicts with immutable memory."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _recorded_at(row: dict[str, Any], line_number: int) -> datetime:
    value = row.get("recorded_at")
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HistoricalPostmortemError(f"line {line_number} has invalid recorded_at") from exc
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise HistoricalPostmortemError(f"line {line_number} recorded_at needs a timezone")
        return stamp.astimezone(timezone.utc)
    day = row.get("date")
    if isinstance(day, str):
        try:
            return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise HistoricalPostmortemError(f"line {line_number} has invalid date") from exc
    raise HistoricalPostmortemError(f"line {line_number} requires recorded_at or date")


def import_failed_trial_ledger(source_path: str | Path,
                               database_path: str | Path) -> dict[str, object]:
    """Store FAIL rows as summary-only postmortems; never penalize an inferred variant.

    Rows retain a hash of their exact source line. The synthetic family/variant identity is
    intentionally unique to the historical trial row and cannot suppress new research.
    """
    path = Path(source_path)
    raw = path.read_bytes()
    source_sha = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HistoricalPostmortemError("historical ledger must be UTF-8 JSONL") from exc
    parsed: list[tuple[int, dict[str, Any], bytes]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise HistoricalPostmortemError(f"line {line_number} is invalid JSON") from exc
        if not isinstance(row, dict):
            raise HistoricalPostmortemError(f"line {line_number} must be a JSON object")
        if str(row.get("verdict", "")).upper() != "FAIL":
            continue
        name = row.get("name")
        failed = row.get("failed")
        if not isinstance(name, str) or not name.strip() or not isinstance(failed, list) \
                or any(not isinstance(code, str) or not code.strip() for code in failed):
            raise HistoricalPostmortemError(f"line {line_number} requires name and reason-coded failed gates")
        _recorded_at(row, line_number)
        parsed.append((line_number, row, line.encode("utf-8")))

    created = 0
    repeated = 0
    with FailureMemory(database_path) as memory:
        memory._con.execute("BEGIN IMMEDIATE")
        try:
            for line_number, row, line_bytes in parsed:
                line_sha = hashlib.sha256(line_bytes).hexdigest()
                trial_name = str(row["name"])
                family = f"historical-trial:{trial_name}"
                variant = {"historical_trial_name": trial_name,
                           "preregistration": row.get("prereg"),
                           "source_line_sha256": line_sha}
                variant_sha = exact_variant_sha256(family, variant)
                failure_id = f"historical-trial:{line_sha}"
                reason_codes = sorted(set(row["failed"]))
                mechanism_sha = hashlib.sha256(_canonical(
                    {"trial_name": trial_name, "failed_gates": reason_codes}).encode()).hexdigest()
                result_sha = hashlib.sha256(_canonical(row).encode()).hexdigest()
                record = FailureRecord(
                    record_id=failure_id, family=family, variant_sha256=variant_sha,
                    mechanism_sha256=mechanism_sha, reason_code="LEGACY_GATE_FAILURE",
                    reason=f"Historical trial recorded FAIL at gates: {', '.join(reason_codes)}",
                    result_sha256=result_sha, source_sha256=source_sha,
                    recorded_at=_recorded_at(row, line_number), evidence_quality="SUMMARY_ONLY",
                    usable_for_repeat_penalty=False,
                    details={"schema": "fb.historical-trial-postmortem.v1",
                             "source_path": path.as_posix(), "source_line": line_number,
                             "source_line_sha256": line_sha, "source_ledger_sha256": source_sha,
                             "original_trial": row,
                             "limitation": "Historical summary does not identify a behavior-complete strategy variant.",
                             "repeat_penalty_permitted": False},
                )
                existing = memory._con.execute(
                    "SELECT body_json FROM failures WHERE record_id=?", (record.record_id,)
                ).fetchone()
                if existing is not None:
                    if json.loads(existing[0]) != record.body():
                        raise HistoricalPostmortemError("historical row ID conflicts with existing immutable memory")
                    repeated += 1
                    continue
                memory.record(record)
                created += 1
            if not memory.audit():
                raise HistoricalPostmortemError("failure memory hash-chain verification failed")
            memory._con.execute("COMMIT")
        except Exception as exc:
            if memory._con.in_transaction:
                memory._con.execute("ROLLBACK")
            if isinstance(exc, (HistoricalPostmortemError, FailureMemoryError)):
                raise
            raise HistoricalPostmortemError("failed historical postmortem import") from exc
    return {"schema": "fb.historical-postmortem-import.v1", "source_sha256": source_sha,
            "failed_rows": len(parsed), "created": created, "idempotent_retries": repeated,
            "summary_only": len(parsed), "repeat_penalty_eligible": 0,
            "interpretation": "Historical FAIL rows are searchable postmortems, not exact-variant evidence or causal findings."}
