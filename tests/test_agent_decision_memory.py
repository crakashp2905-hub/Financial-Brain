from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from financial_brain.agents.decision_memory import (
    AgentBelief,
    AgentDecisionMemory,
    DecisionMemoryError,
)


AT = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
SHA = hashlib.sha256(b"frozen-evidence").hexdigest()


def belief(memory_id: str = "memory-1", **changes: object) -> AgentBelief:
    args: dict[str, object] = {
        "memory_id": memory_id,
        "agent_id": "risk-critic-v1",
        "model_id": "ruleset-risk",
        "model_version": "1.2.0",
        "model_checkpoint_sha256": SHA,
        "hypothesis_id": "hypothesis-42",
        "input_sha256": SHA,
        "known_as_of_utc": AT,
        "recorded_at_utc": AT,
        "belief": {"decision": "HOLD", "rationale": "uncertain fill quality"},
        "uncertainty": {"confidence": 0.42, "interval": [0.20, 0.65]},
        "contradictions": ("evidence:volume-disagrees",),
    }
    args.update(changes)
    return AgentBelief(**args)  # type: ignore[arg-type]


def test_pre_outcome_memory_preserves_model_state_and_known_asof(tmp_path):
    memory = AgentDecisionMemory(tmp_path / "memory.sqlite")
    recorded = memory.record(belief())
    assert recorded["created"] is True
    assert memory.verify()
    rows = memory.records(agent_id="risk-critic-v1", hypothesis_id="hypothesis-42")
    assert len(rows) == 1
    payload = rows[0]["payload"]
    assert payload["model_checkpoint_sha256"] == SHA
    assert payload["known_as_of_utc"] == AT.isoformat()
    assert payload["contradictions"] == ["evidence:volume-disagrees"]
    assert payload["outcome_visibility"] == "PRE_OUTCOME"
    assert "outcome_id" not in payload


def test_memory_rejects_future_knowledge_and_any_outcome_labels(tmp_path):
    with pytest.raises(DecisionMemoryError, match="cannot postdate"):
        belief(known_as_of_utc=AT.replace(hour=11)).body()
    with pytest.raises(DecisionMemoryError, match="cannot contain outcome"):
        belief(outcome_id="realized-net-profit").body()
    with pytest.raises(DecisionMemoryError, match="cannot contain outcome"):
        belief(observed_outcome_ids=("trade-closed-win",)).body()


def test_correction_is_appended_and_cannot_cross_agent_or_hypothesis(tmp_path):
    memory = AgentDecisionMemory(tmp_path / "memory.sqlite")
    memory.record(belief())
    corrected = belief("memory-2", supersedes_memory_id="memory-1",
                       belief={"decision": "REVIEW", "rationale": "new source arrived"})
    memory.record(corrected)
    assert [row["payload"]["memory_id"] for row in memory.records()] == ["memory-1", "memory-2"]
    assert memory.records()[0]["payload"]["belief"]["decision"] == "HOLD"
    with pytest.raises(DecisionMemoryError, match="identity"):
        memory.record(belief("memory-bad", supersedes_memory_id="memory-1", agent_id="other-agent"))
    assert memory.verify()


def test_identical_retry_is_idempotent_but_changed_same_id_is_conflict(tmp_path):
    memory = AgentDecisionMemory(tmp_path / "memory.sqlite")
    first = memory.record(belief())
    repeated = memory.record(belief())
    assert first["event_sha256"] == repeated["event_sha256"]
    assert repeated["created"] is False
    with pytest.raises(DecisionMemoryError, match="different immutable"):
        memory.record(belief(belief={"decision": "BUY"}))
    assert len(memory.records()) == 1


def test_sqlite_protects_memory_and_hash_chain_detects_tampering(tmp_path):
    path = tmp_path / "memory.sqlite"
    memory = AgentDecisionMemory(path)
    memory.record(belief())
    con = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM agent_decision_memory_events")
    con.close()
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER agent_memory_no_update")
    con.execute("UPDATE agent_decision_memory_events SET event_json=?", (json.dumps({"tampered": True}),))
    con.commit()
    con.close()
    assert not memory.verify()
