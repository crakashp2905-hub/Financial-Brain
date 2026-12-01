"""Owner approvals (FE-0008, FE-0129, FE-0142) - humans only, scoped, expiring.

An approval binds a human actor to one subject and one exact scope (a hash of the charter, limits or instrument
list being approved). It is rejected when the actor is not a human, when it has expired, when it is not yet valid,
or when the scope hash no longer matches (a stale approval for an older charter).
"""
from __future__ import annotations

import re
import hashlib
import json
import base64
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

APPROVAL_KINDS = frozenset({
    "STRATEGY_ENROLLMENT", "ACCOUNT", "VENUE", "LEVERAGE", "CAPITAL", "LIVE_CASH_ENABLE",
    "PROTECTED_TRIAL", "TRIAL_BUDGET_AMENDMENT", "Q1_PROTOCOL_AMENDMENT",
    "MICRO_RISK_BUDGET", "DISARM_RESET", "DATA_EXCLUSION_REVIEW", "HOLDOUT_ACCESS",
    "SCIENTIFIC_NOVELTY", "DATA_SOURCE_ENROLLMENT", "HIGH_RISK_DERIVATIVE",
    "STATISTICAL_THRESHOLD", "CAPITAL_CAP", "STRATEGY_FAMILY", "BROKER_FLAG",
    "TRAINING_RISK_LIMIT_CHANGE", "BROKER_DRY_RUN", "PAPER_SESSION_OPERATIONS",
    "PAPER_RECOMMENDATION",
})
#: Actor identifiers that name software, not a person. Matched case-insensitively at the start of the id.
_AGENT_ID = re.compile(r"^(agent|ai|llm|bot|claude|gpt|assistant|system|automation|cron|ci|script|model)([:/_\- ]|$)",
                       re.IGNORECASE)
_SHA = re.compile(r"^[0-9a-f]{64}$")


class ApprovalError(ValueError):
    pass


def approval_scope_sha256(scope: dict) -> str:
    """Return a deterministic digest for the exact JSON-compatible scope being approved."""
    try:
        encoded = json.dumps(scope, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ApprovalError("approval scope must be finite JSON-compatible data") from exc
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class Approval:
    kind: str
    subject: str
    scope_sha256: str
    actor_id: str
    actor_type: str
    approved_at_utc: datetime
    expires_at_utc: datetime
    adr_ref: str | None = None
    signature_b64: str | None = None


def approval_signed_payload(approval: Approval) -> bytes:
    """Canonical bytes that an approved actor must sign with its Ed25519 key.

    The signature field is excluded. The timestamps are normalized to UTC, so an
    equivalent offset representation cannot change the meaning of a signed receipt.
    """
    body = {
        "kind": approval.kind,
        "subject": approval.subject,
        "scope_sha256": approval.scope_sha256,
        "actor_id": approval.actor_id,
        "actor_type": approval.actor_type,
        "approved_at_utc": approval.approved_at_utc.astimezone(timezone.utc).isoformat(),
        "expires_at_utc": approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
        "adr_ref": approval.adr_ref,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def verify_approval_signature(approval: Approval, *, public_key: bytes) -> None:
    """Require a valid signature from the externally configured key for this actor."""
    if not approval.signature_b64:
        raise ApprovalError("approval receipt is unsigned")
    try:
        signature = base64.b64decode(approval.signature_b64, validate=True)
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, approval_signed_payload(approval))
    except ImportError as exc:
        raise ApprovalError("cryptography is required to verify approval receipts") from exc
    except (ValueError, InvalidSignature) as exc:
        raise ApprovalError("approval signature is invalid") from exc


def _approval_body(approval: Approval) -> dict[str, str | None]:
    return {
        "kind": approval.kind,
        "subject": approval.subject,
        "scope_sha256": approval.scope_sha256,
        "actor_id": approval.actor_id,
        "actor_type": approval.actor_type,
        "approved_at_utc": approval.approved_at_utc.astimezone(timezone.utc).isoformat(),
        "expires_at_utc": approval.expires_at_utc.astimezone(timezone.utc).isoformat(),
        "adr_ref": approval.adr_ref,
        "signature_b64": approval.signature_b64,
    }


class ApprovalReceiptStore:
    """Append-only signed approval journal with a verifiable SQLite hash chain.

    Actor public keys are supplied by trusted deployment configuration, not loaded from
    the journal. Signatures establish integrity and key ownership; an external identity
    provider must still establish that a key belongs to an authorized human.
    """

    _ZERO_HASH = "0" * 64

    def __init__(self, path: Path, *, trusted_actor_keys: Mapping[str, bytes]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._trusted_actor_keys = dict(trusted_actor_keys)
        if any(not actor.strip() or not isinstance(key, bytes) or len(key) != 32
               for actor, key in self._trusted_actor_keys.items()):
            raise ApprovalError("trusted actor keys must map named actors to 32-byte Ed25519 keys")
        self._con = sqlite3.connect(str(self.path), isolation_level=None, timeout=30)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS approval_receipts (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            receipt_sha256 TEXT NOT NULL UNIQUE,
            previous_sha256 TEXT NOT NULL,
            body_json TEXT NOT NULL
        )""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS approval_receipts_no_update
            BEFORE UPDATE ON approval_receipts BEGIN
            SELECT RAISE(ABORT, 'approval receipts are immutable'); END""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS approval_receipts_no_delete
            BEFORE DELETE ON approval_receipts BEGIN
            SELECT RAISE(ABORT, 'approval receipts are immutable'); END""")

    def close(self) -> None:
        self._con.close()

    def _verify_chain(self) -> str:
        previous = self._ZERO_HASH
        rows = self._con.execute(
            "SELECT sequence, receipt_sha256, previous_sha256, body_json "
            "FROM approval_receipts ORDER BY sequence").fetchall()
        for expected_sequence, (sequence, digest, prior, body_json) in enumerate(rows, 1):
            if sequence != expected_sequence or prior != previous:
                raise ApprovalError("approval receipt journal sequence or chain is broken")
            expected = hashlib.sha256(
                json.dumps({"sequence": sequence, "previous_sha256": prior,
                            "body_json": body_json}, sort_keys=True, separators=(",", ":")
                           ).encode("utf-8")).hexdigest()
            if digest != expected:
                raise ApprovalError("approval receipt journal hash is invalid")
            previous = digest
        return previous

    def append(self, approval: Approval, *, now: datetime) -> str:
        """Validate, authenticate, and durably append a signed approval exactly once."""
        validate_approval(approval, kind=approval.kind, subject=approval.subject,
                          scope_sha256=approval.scope_sha256, now=now)
        public_key = self._trusted_actor_keys.get(approval.actor_id)
        if public_key is None:
            raise ApprovalError("approval actor has no externally trusted public key")
        verify_approval_signature(approval, public_key=public_key)
        body_json = json.dumps(_approval_body(approval), sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False, allow_nan=False)
        self._con.execute("BEGIN IMMEDIATE")
        try:
            previous = self._verify_chain()
            sequence = self._con.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM approval_receipts").fetchone()[0]
            digest = hashlib.sha256(json.dumps(
                {"sequence": sequence, "previous_sha256": previous, "body_json": body_json},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False).encode("utf-8")).hexdigest()
            self._con.execute("INSERT INTO approval_receipts "
                              "(sequence,receipt_sha256,previous_sha256,body_json) VALUES (?,?,?,?)",
                              [sequence, digest, previous, body_json])
            self._con.execute("COMMIT")
            return digest
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def find(self, *, kind: str, subject: str, scope_sha256: str,
             now: datetime) -> Approval | None:
        """Return the newest valid matching receipt, verifying the entire chain first."""
        self._verify_chain()
        rows = self._con.execute(
            "SELECT body_json FROM approval_receipts ORDER BY sequence DESC").fetchall()
        for (body_json,) in rows:
            body = json.loads(body_json)
            if (body.get("kind"), body.get("subject"), body.get("scope_sha256")) != (
                    kind, subject, scope_sha256):
                continue
            approval = Approval(
                kind=body["kind"], subject=body["subject"], scope_sha256=body["scope_sha256"],
                actor_id=body["actor_id"], actor_type=body["actor_type"],
                approved_at_utc=datetime.fromisoformat(body["approved_at_utc"]),
                expires_at_utc=datetime.fromisoformat(body["expires_at_utc"]),
                adr_ref=body["adr_ref"], signature_b64=body["signature_b64"],
            )
            try:
                validate_approval(approval, kind=kind, subject=subject,
                                  scope_sha256=scope_sha256, now=now)
                public_key = self._trusted_actor_keys.get(approval.actor_id)
                if public_key is None:
                    raise ApprovalError("approval actor has no externally trusted public key")
                verify_approval_signature(approval, public_key=public_key)
            except ApprovalError:
                continue
            return approval
        return None


def is_agent_actor(actor_id: str, actor_type: str) -> bool:
    return actor_type != "human" or bool(_AGENT_ID.match(actor_id.strip()))


def validate_approval(approval: Approval, *, kind: str, subject: str, scope_sha256: str, now: datetime) -> None:
    """Raise :class:`ApprovalError` unless ``approval`` is a valid human approval for exactly this scope."""
    if kind not in APPROVAL_KINDS:
        raise ApprovalError(f"unknown approval kind {kind}")
    if approval.kind != kind:
        raise ApprovalError(f"approval is for {approval.kind}, not {kind}")
    if is_agent_actor(approval.actor_id, approval.actor_type):
        raise ApprovalError("agent or non-human actors cannot approve")
    if not approval.actor_id.strip():
        raise ApprovalError("approval has no named human")
    if not _SHA.match(scope_sha256) or not _SHA.match(approval.scope_sha256):
        raise ApprovalError("scope hash must be sha256 hex")
    if approval.subject != subject:
        raise ApprovalError("approval names a different subject")
    if approval.scope_sha256 != scope_sha256:
        raise ApprovalError("stale approval: scope hash changed since approval")
    for stamp in (now, approval.approved_at_utc, approval.expires_at_utc):
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ApprovalError("approval and clock timestamps must be timezone-aware")
    now_utc = now.astimezone(timezone.utc)
    if now_utc < approval.approved_at_utc.astimezone(timezone.utc):
        raise ApprovalError("approval is not yet valid")
    if now_utc >= approval.expires_at_utc.astimezone(timezone.utc):
        raise ApprovalError("approval has expired")
