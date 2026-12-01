from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

import pytest

from financial_brain.agents.evidence_graph import (
    AgentEvidenceGraph,
    EvidenceGraphError,
    EvidenceNode,
)


HYPOTHESIS = "hypothesis-1"
AT = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
ARTIFACT = hashlib.sha256(b"artifact").hexdigest()


def node(node_id: str, kind: str, *, known: datetime = AT, recorded: datetime = AT,
         actor: str = "agent-a",
         supersedes: str | None = None, uncertainty: dict[str, object] | None = None) -> EvidenceNode:
    extra = (uncertainty if uncertainty is not None
             else {"confidence": 0.4, "source": "fixture"})
    if kind == "PROMOTION_DECISION" and uncertainty is None:
        extra = {**extra, "promotion_authority": False}
    return EvidenceNode(node_id, kind, HYPOTHESIS, ARTIFACT, recorded, known, actor, extra,
                        ("conflicting-source-1",) if kind == "CRITIQUE" else (), supersedes)


def make_lineage(graph: AgentEvidenceGraph) -> list[str]:
    nodes = [node("h", "HYPOTHESIS"), node("i", "INPUT"), node("m", "MODEL"),
             node("b", "BACKTEST"), node("c", "CRITIQUE"), node("o", "OUTCOME"),
             node("p", "PROMOTION_DECISION")]
    for item in nodes:
        assert graph.append_node(item)["created"] is True
    for left, right in zip(("h", "i", "m", "b", "c", "o"),
                           ("i", "m", "b", "c", "o", "p")):
        graph.append_edge(hypothesis_id=HYPOTHESIS, from_node_id=left, to_node_id=right)
    return [item.node_id for item in nodes]


def test_graph_captures_complete_lineage_and_canonical_retry(tmp_path):
    graph = AgentEvidenceGraph(tmp_path / "evidence.sqlite")
    node_ids = make_lineage(graph)
    assert graph.verify()
    assert len(graph.events()) == 13
    assert graph.append_node(node("h", "HYPOTHESIS"))["created"] is False
    assert graph.append_edge(hypothesis_id=HYPOTHESIS, from_node_id="h", to_node_id="i")["created"] is False
    assert graph.verify()
    assert node_ids == ["h", "i", "m", "b", "c", "o", "p"]


def test_graph_rejects_missing_root_temporal_leakage_and_wrong_edge_type(tmp_path):
    graph = AgentEvidenceGraph(tmp_path / "evidence.sqlite")
    with pytest.raises(EvidenceGraphError, match="hypothesis root"):
        graph.append_node(node("i", "INPUT"))
    graph.append_node(node("h", "HYPOTHESIS", known=AT.replace(hour=11),
                           recorded=AT.replace(hour=12)))
    graph.append_node(node("i", "INPUT"))
    with pytest.raises(EvidenceGraphError, match="not known"):
        graph.append_edge(hypothesis_id=HYPOTHESIS, from_node_id="h", to_node_id="i")
    graph.append_node(node("m", "MODEL"))
    with pytest.raises(EvidenceGraphError, match="type contract"):
        graph.append_edge(hypothesis_id=HYPOTHESIS, from_node_id="m", to_node_id="i")


def test_corrections_append_without_mutating_original_and_are_scoped(tmp_path):
    graph = AgentEvidenceGraph(tmp_path / "evidence.sqlite")
    graph.append_node(node("h", "HYPOTHESIS"))
    first = graph.append_node(node("i", "INPUT"))
    correction = node("i-correction", "INPUT", supersedes="i", actor="data-auditor")
    second = graph.append_node(correction)
    assert first["created"] is True and second["created"] is True
    assert [event["payload"]["node_id"] for event in graph.events()
            if event["event_type"] == "NODE"] == ["h", "i", "i-correction"]
    with pytest.raises(EvidenceGraphError, match="existing node"):
        graph.append_node(node("bad-correction", "INPUT", supersedes="missing"))
    assert graph.verify()


def test_promotion_decision_requires_outcome_and_cannot_claim_authority(tmp_path):
    graph = AgentEvidenceGraph(tmp_path / "evidence.sqlite")
    graph.append_node(node("h", "HYPOTHESIS"))
    with pytest.raises(EvidenceGraphError, match="explicit outcome"):
        graph.append_node(node("p", "PROMOTION_DECISION"))
    graph.append_node(node("o", "OUTCOME"))
    graph.append_node(node("p", "PROMOTION_DECISION"))
    with pytest.raises(EvidenceGraphError, match="cannot claim promotion authority"):
        graph.append_node(node("unsafe", "PROMOTION_DECISION",
                               uncertainty={"promotion_authority": True}))
    assert graph.verify()


def test_sqlite_rejects_update_and_delete_and_hash_chain_detects_corruption(tmp_path):
    path = tmp_path / "evidence.sqlite"
    graph = AgentEvidenceGraph(path)
    graph.append_node(node("h", "HYPOTHESIS"))
    con = sqlite3.connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE agent_evidence_events SET event_type='CORRUPT'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM agent_evidence_events")
    con.close()
    con = sqlite3.connect(path)
    con.execute("DROP TRIGGER agent_evidence_no_update")
    con.execute("UPDATE agent_evidence_events SET event_json='{}'")
    con.commit()
    con.close()
    assert not graph.verify()
