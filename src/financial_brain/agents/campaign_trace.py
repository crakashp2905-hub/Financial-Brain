"""Durable, append-only campaign trace records for research-agent workflows.

Prompt bodies must be redacted by the caller before storage. This ledger records
reviewable prompt text, content hashes, tool-call evidence, code revisions, test
outcomes, and rejection reasons without storing credentials or live order payloads.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ZERO_HASH = "0" * 64
MAX_EVENT_BYTES = 512_000
MAX_PROMPT_CHARS = 100_000
EVENT_KINDS = frozenset({"PROMPT_CAPTURED", "TOOL_CALL", "CODE_REVISION", "TEST_RUN", "REJECTION",
                         "CAMPAIGN_EVENT"})


class CampaignTraceError(ValueError):
    """Invalid, conflicting, or corrupted campaign trace event."""


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CampaignTraceError("trace payload must be finite JSON-compatible data") from exc


def _sha256(value: str) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


class CampaignTraceStore:
    """SQLite-backed append-only event chains with retry-safe event IDs."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS campaign_trace (
                campaign_id TEXT NOT NULL,
                sequence INTEGER NOT NULL CHECK(sequence >= 0),
                event_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                PRIMARY KEY(campaign_id, sequence),
                UNIQUE(campaign_id, event_id)
            )""")
            con.execute("""CREATE TRIGGER IF NOT EXISTS campaign_trace_no_update
                BEFORE UPDATE ON campaign_trace BEGIN
                    SELECT RAISE(ABORT, 'campaign trace is append-only');
                END""")
            con.execute("""CREATE TRIGGER IF NOT EXISTS campaign_trace_no_delete
                BEFORE DELETE ON campaign_trace BEGIN
                    SELECT RAISE(ABORT, 'campaign trace is append-only');
                END""")
            con.commit()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    @staticmethod
    def _validate_event(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if kind not in EVENT_KINDS or not isinstance(payload, dict):
            raise CampaignTraceError("unknown trace event or non-object payload")
        body = dict(payload)
        if kind == "PROMPT_CAPTURED":
            prompt = body.get("redacted_prompt")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
                raise CampaignTraceError("prompt event requires bounded, non-empty redacted_prompt")
            if body.get("contains_unredacted_secrets") is True:
                raise CampaignTraceError("unredacted prompt secrets cannot be stored")
            body["prompt_sha256"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            for key in ("purpose", "template_id"):
                if not isinstance(body.get(key), str) or not body[key].strip():
                    raise CampaignTraceError(f"prompt event requires {key}")
        elif kind == "TOOL_CALL":
            for key in ("tool_id", "decision"):
                if not isinstance(body.get(key), str) or not body[key].strip():
                    raise CampaignTraceError(f"tool call requires {key}")
            if body["decision"] not in {"ALLOWED", "DENIED", "ERROR"}:
                raise CampaignTraceError("tool call decision must be ALLOWED, DENIED, or ERROR")
            for key in ("request_sha256", "response_sha256"):
                if body.get(key) is not None and not _sha256(body[key]):
                    raise CampaignTraceError(f"{key} must be lowercase sha256 hex when present")
            if body["decision"] != "ALLOWED" and not str(body.get("reason", "")).strip():
                raise CampaignTraceError("denied or failed tool calls require a reason")
        elif kind == "CODE_REVISION":
            for key in ("revision_id", "diff_sha256", "rationale"):
                value = body.get(key)
                if not isinstance(value, str) or not value.strip():
                    raise CampaignTraceError(f"code revision requires {key}")
            if not _sha256(body["diff_sha256"]):
                raise CampaignTraceError("diff_sha256 must be lowercase sha256 hex")
            paths = body.get("changed_paths")
            if not isinstance(paths, list) or any(not isinstance(item, str) or not item for item in paths):
                raise CampaignTraceError("changed_paths must be a list of non-empty paths")
        elif kind == "TEST_RUN":
            for key in ("revision_id", "suite_id"):
                if not isinstance(body.get(key), str) or not body[key].strip():
                    raise CampaignTraceError(f"test run requires {key}")
            if isinstance(body.get("exit_code"), bool) or not isinstance(body.get("exit_code"), int):
                raise CampaignTraceError("test run exit_code must be an integer")
            for key in ("stdout_sha256", "stderr_sha256"):
                if not _sha256(body.get(key)):
                    raise CampaignTraceError(f"{key} must be lowercase sha256 hex")
            if body["exit_code"] != 0 and not str(body.get("failure_reason", "")).strip():
                raise CampaignTraceError("failed test runs require a failure_reason")
        elif kind == "REJECTION":
            for key in ("revision_id", "reason"):
                if not isinstance(body.get(key), str) or not body[key].strip():
                    raise CampaignTraceError(f"rejection requires {key}")
        elif kind == "CAMPAIGN_EVENT":
            if not isinstance(body.get("campaign_event_kind"), str) or not body["campaign_event_kind"].strip():
                raise CampaignTraceError("campaign event requires campaign_event_kind")
            if not isinstance(body.get("event_payload"), dict):
                raise CampaignTraceError("campaign event requires object event_payload")
        encoded = _canonical(body).encode("utf-8")
        if len(encoded) > MAX_EVENT_BYTES:
            raise CampaignTraceError("trace event exceeds the size limit")
        return body

    def append(self, *, campaign_id: str, event_id: str, kind: str,
               payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(campaign_id, str) or not campaign_id.strip():
            raise CampaignTraceError("campaign_id is required")
        if not isinstance(event_id, str) or not event_id.strip():
            raise CampaignTraceError("stable event_id is required for retry-safe append")
        clean = self._validate_event(kind, payload)
        payload_json = _canonical(clean)
        with closing(self._connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            existing = con.execute("""SELECT * FROM campaign_trace
                WHERE campaign_id = ? AND event_id = ?""", [campaign_id, event_id]).fetchone()
            if existing is not None:
                if existing["kind"] != kind or existing["payload_json"] != payload_json:
                    raise CampaignTraceError("event_id was already used for a different trace event")
                con.commit()
                return self._as_event(existing)
            last = con.execute("""SELECT sequence, event_hash FROM campaign_trace
                WHERE campaign_id = ? ORDER BY sequence DESC LIMIT 1""", [campaign_id]).fetchone()
            sequence = 0 if last is None else int(last["sequence"]) + 1
            previous_hash = ZERO_HASH if last is None else str(last["event_hash"])
            recorded_at = datetime.now(timezone.utc).isoformat()
            body = {"campaign_id": campaign_id, "sequence": sequence, "event_id": event_id,
                    "kind": kind, "payload": clean, "recorded_at_utc": recorded_at,
                    "previous_hash": previous_hash}
            event_hash = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
            con.execute("""INSERT INTO campaign_trace
                (campaign_id, sequence, event_id, kind, payload_json, recorded_at_utc,
                 previous_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        [campaign_id, sequence, event_id, kind, payload_json, recorded_at,
                         previous_hash, event_hash])
            con.commit()
            return {**body, "sha256": event_hash}

    @staticmethod
    def _as_event(row: sqlite3.Row) -> dict[str, Any]:
        return {"campaign_id": row["campaign_id"], "sequence": row["sequence"],
                "event_id": row["event_id"], "kind": row["kind"],
                "payload": json.loads(row["payload_json"]),
                "recorded_at_utc": row["recorded_at_utc"],
                "previous_hash": row["previous_hash"], "sha256": row["event_hash"]}

    def events(self, campaign_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            rows = con.execute("SELECT * FROM campaign_trace WHERE campaign_id = ? ORDER BY sequence",
                               [campaign_id]).fetchall()
        return [self._as_event(row) for row in rows]

    def verify(self, campaign_id: str) -> tuple[bool, str]:
        """Verify sequence, predecessor links, canonical payloads and every event digest."""
        previous = ZERO_HASH
        for sequence, event in enumerate(self.events(campaign_id)):
            if event["sequence"] != sequence or event["previous_hash"] != previous:
                return False, f"chain_gap_or_link_mismatch:{sequence}"
            body = {key: event[key] for key in (
                "campaign_id", "sequence", "event_id", "kind", "payload", "recorded_at_utc", "previous_hash")}
            digest = hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()
            if digest != event["sha256"]:
                return False, f"event_hash_mismatch:{sequence}"
            previous = digest
        return True, "OK"
