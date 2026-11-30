"""Durable append-only archive for terminal research-campaign outcomes."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..forward_edge.claim_tier import ClaimTier, TierEvidence, qualify_claim

ARCHIVABLE = frozenset({"NO_EDGE_FOUND", "REJECTED"})
SCHEMA = "fb.research-outcome-archive.v4"
LEGACY_V3_SCHEMA = "fb.research-outcome-archive.v3"
LEGACY_V2_SCHEMA = "fb.research-outcome-archive.v2"
LEGACY_V1_SCHEMA = "fb.research-outcome-archive.v1"


class ArchiveConflict(ValueError):
    """A hypothesis already has an immutable, different archived result."""


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class ResearchOutcomeArchive:
    """Persist negative findings; identical retries are idempotent, conflicts fail."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS research_outcome_archive (
                sequence INTEGER PRIMARY KEY,
                hypothesis_id TEXT NOT NULL UNIQUE,
                content_sha256 TEXT NOT NULL,
                record_sha256 TEXT NOT NULL UNIQUE,
                previous_sha256 TEXT NOT NULL,
                record_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS research_outcome_archive_no_update
            BEFORE UPDATE ON research_outcome_archive
            BEGIN SELECT RAISE(ABORT, 'research outcome archive is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS research_outcome_archive_no_delete
            BEFORE DELETE ON research_outcome_archive
            BEGIN SELECT RAISE(ABORT, 'research outcome archive is append-only'); END;
            """
        )
        return con

    @staticmethod
    def _content(result: dict[str, Any], fixture_sha256: str) -> dict[str, Any]:
        if result.get("outcome") not in ARCHIVABLE:
            raise ValueError("only NO_EDGE_FOUND and REJECTED outcomes may be archived")
        fields = ("hypothesis_id", "parent_hypothesis_id", "family_id", "contract_sha256", "trace_sha256")
        for field in fields:
            if not isinstance(result.get(field), str) or not result[field].strip():
                raise ValueError(f"campaign result requires {field}")
        if result["hypothesis_id"] == result["parent_hypothesis_id"]:
            raise ValueError("archived hypothesis must be a descendant of its parent")
        for value in (fixture_sha256, result["contract_sha256"], result["trace_sha256"]):
            if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
                raise ValueError("fixture, contract and trace fingerprints must be lowercase SHA-256")
        metrics = result.get("metrics")
        if not isinstance(metrics, dict):
            raise ValueError("campaign metrics must be an object")
        if any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
               for value in metrics.values()):
            raise ValueError("campaign metrics must contain only finite numbers")
        gate_eligible = result.get("research_gate_eligible")
        rejection_codes = result.get("rejection_codes")
        gate_evidence_sha256 = result.get("gate_evidence_sha256")
        if not isinstance(gate_eligible, bool):
            raise ValueError("campaign result requires an explicit research_gate_eligible boolean")
        if (not isinstance(rejection_codes, list)
                or any(not isinstance(code, str) or not code.strip() for code in rejection_codes)
                or len(set(rejection_codes)) != len(rejection_codes)):
            raise ValueError("campaign result requires unique research rejection codes")
        if gate_eligible != (not rejection_codes):
            raise ValueError("campaign gate eligibility must agree with rejection codes")
        if (not isinstance(gate_evidence_sha256, str) or len(gate_evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in gate_evidence_sha256)):
            raise ValueError("campaign result requires gate evidence SHA-256")
        outcome_record = result.get("research_outcome")
        if not isinstance(outcome_record, dict):
            raise ValueError("campaign result requires a typed research_outcome record")
        record_body = {key: value for key, value in outcome_record.items() if key != "record_sha256"}
        record_bytes = _canonical(record_body).encode("utf-8")
        if (outcome_record.get("schema") != "fb.research-outcome.v1"
                or hashlib.sha256(record_bytes).hexdigest() != outcome_record.get("record_sha256")
                or outcome_record.get("hypothesis_id") != result["hypothesis_id"]
                or outcome_record.get("evidence_tier") != "FIXTURE"
                or outcome_record.get("promotion_authority") is not False):
            raise ValueError("campaign research_outcome must be valid, fixture-tier and non-promoting")
        outcome_status = outcome_record.get("status")
        expected_statuses = {"NO_EDGE_FOUND": {"NO_EDGE"},
                             "REJECTED": {"FAIL", "INSUFFICIENT_EVIDENCE"}}
        if outcome_status not in expected_statuses[result["outcome"]]:
            raise ValueError("campaign outcome and typed research_outcome status disagree")
        evidence_refs = outcome_record.get("evidence_refs")
        if (not isinstance(evidence_refs, list)
                or not any(isinstance(ref, dict) and ref.get("sha256") == gate_evidence_sha256
                           for ref in evidence_refs)):
            raise ValueError("typed research_outcome must reference the shared gate evidence digest")
        claim = result.get("forward_edge_claim")
        expected_tiers = {"FIXTURE": "FIXTURE", "REPLAY": "HISTORICAL",
                          "LOCAL_PAPER": "LOCAL_PAPER", "ATTESTED_FORWARD": "INDEPENDENT_FORWARD"}
        if not isinstance(claim, dict):
            raise ValueError("campaign result requires a canonical forward_edge_claim")
        adr_hashes = claim.get("adr_sha256")
        tier_evidence = claim.get("tier_evidence")
        if (claim.get("trial_id") != result["hypothesis_id"]
                or claim.get("tier") != expected_tiers[outcome_record["evidence_tier"]]
                or claim.get("qualification") != claim.get("tier")
                or claim.get("outcome_sha256") != outcome_record.get("record_sha256")
                or claim.get("promotion_allowed") is not False
                or claim.get("release_authorized") is not False
                or not isinstance(tier_evidence, dict)
                or not isinstance(adr_hashes, dict)
                or set(adr_hashes) != {"ADR-0004", "ADR-0005", "ADR-0006"}
                or any(not isinstance(digest, str) or len(digest) != 64
                       or any(char not in "0123456789abcdef" for char in digest)
                       for digest in adr_hashes.values())):
            raise ValueError("forward_edge_claim does not preserve the canonical outcome tier and limits")
        try:
            tier_label = qualify_claim(ClaimTier(claim["tier"]), TierEvidence(**tier_evidence))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"forward_edge_claim fails canonical claim-tier qualification: {exc}") from exc
        claim_body = {"trial_id": claim["trial_id"], "tier": tier_label,
                      "tier_evidence": tier_evidence, "adr_sha256": adr_hashes,
                      "outcome_sha256": claim["outcome_sha256"]}
        if hashlib.sha256(_canonical(claim_body).encode("utf-8")).hexdigest() != claim.get("claim_sha256"):
            raise ValueError("forward_edge_claim digest is invalid")
        return {
            "schema": SCHEMA, "hypothesis_id": result["hypothesis_id"],
            "parent_hypothesis_id": result["parent_hypothesis_id"], "family_id": result["family_id"],
            "outcome": result["outcome"], "contract_sha256": result["contract_sha256"],
            "fixture_sha256": fixture_sha256, "metrics": metrics,
            "research_gate_eligible": gate_eligible, "rejection_codes": rejection_codes,
            "gate_evidence_sha256": gate_evidence_sha256,
            "research_outcome": outcome_record,
            "forward_edge_claim": claim,
            "critique": result.get("critique", []), "trace_sha256": result["trace_sha256"],
        }

    def archive(self, result: dict[str, Any], fixture_sha256: str) -> dict[str, Any]:
        content = self._content(result, fixture_sha256)
        content_hash = _sha256(_canonical(content))
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            existing = con.execute(
                "SELECT content_sha256, record_json, record_sha256 FROM research_outcome_archive "
                "WHERE hypothesis_id=?", (content["hypothesis_id"],),
            ).fetchone()
            if existing is not None:
                if existing["content_sha256"] != content_hash:
                    raise ArchiveConflict("hypothesis already has a different immutable archived outcome")
                con.execute("COMMIT")
                return {"created": False, **json.loads(existing["record_json"]),
                        "record_sha256": existing["record_sha256"]}

            previous = con.execute(
                "SELECT sequence, record_sha256 FROM research_outcome_archive ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 0 if previous is None else int(previous["sequence"]) + 1
            previous_hash = "0" * 64 if previous is None else str(previous["record_sha256"])
            record = {
                **content, "sequence": sequence, "previous_sha256": previous_hash,
                "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            }
            record_json = _canonical(record)
            record_hash = _sha256(record_json)
            con.execute(
                "INSERT INTO research_outcome_archive "
                "(sequence, hypothesis_id, content_sha256, record_sha256, previous_sha256, record_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sequence, content["hypothesis_id"], content_hash, record_hash, previous_hash, record_json),
            )
            con.execute("COMMIT")
            return {"created": True, **record, "record_sha256": record_hash}
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def verify(self) -> bool:
        con = self._connect()
        try:
            previous_hash = "0" * 64
            rows = con.execute(
                "SELECT sequence, content_sha256, record_sha256, previous_sha256, record_json "
                "FROM research_outcome_archive ORDER BY sequence"
            )
            try:
                for expected_sequence, row in enumerate(rows):
                    record = json.loads(row["record_json"])
                    common = (
                        "schema", "hypothesis_id", "parent_hypothesis_id", "family_id", "outcome",
                        "contract_sha256", "fixture_sha256", "metrics", "critique", "trace_sha256"
                    )
                    fields: tuple[str, ...]
                    if record.get("schema") == SCHEMA:
                        fields = common[:8] + ("research_gate_eligible", "rejection_codes",
                                               "gate_evidence_sha256", "research_outcome",
                                               "forward_edge_claim") + common[8:]
                    elif record.get("schema") == LEGACY_V3_SCHEMA:
                        fields = common[:8] + ("research_gate_eligible", "rejection_codes",
                                               "gate_evidence_sha256", "research_outcome") + common[8:]
                    elif record.get("schema") == LEGACY_V2_SCHEMA:
                        fields = common[:8] + ("research_gate_eligible", "rejection_codes",
                                               "gate_evidence_sha256") + common[8:]
                    elif record.get("schema") == LEGACY_V1_SCHEMA:
                        fields = common
                    else:
                        return False
                    content = {key: record[key] for key in fields}
                    if (row["sequence"] != expected_sequence or record.get("sequence") != expected_sequence
                            or record.get("previous_sha256") != previous_hash or row["previous_sha256"] != previous_hash
                            or _sha256(_canonical(content)) != row["content_sha256"]
                            or _sha256(_canonical(record)) != row["record_sha256"]):
                        return False
                    previous_hash = row["record_sha256"]
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                return False
            return True
        finally:
            con.close()

    def records(self) -> list[dict[str, Any]]:
        con = self._connect()
        try:
            return [json.loads(row[0]) for row in con.execute(
                "SELECT record_json FROM research_outcome_archive ORDER BY sequence"
            )]
        finally:
            con.close()
