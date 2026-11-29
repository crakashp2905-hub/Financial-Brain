import hashlib
import json
import sqlite3

import pytest

from financial_brain.agents.campaign_trace import CampaignTraceError, CampaignTraceStore
from financial_brain.agents.research_campaign import Campaign


def test_trace_persists_prompt_tool_revision_test_and_rejection_chain(tmp_path):
    path = tmp_path / "campaign.sqlite3"
    store = CampaignTraceStore(path)
    prompt = "Classify the cited filing. [redacted]"
    prompt_event = store.append(
        campaign_id="campaign-1", event_id="prompt-1", kind="PROMPT_CAPTURED",
        payload={"purpose": "classify", "template_id": "filing-v2", "redacted_prompt": prompt})
    assert prompt_event["payload"]["prompt_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    store.append(campaign_id="campaign-1", event_id="tool-1", kind="TOOL_CALL",
                 payload={"tool_id": "fixture_backtest", "decision": "DENIED",
                          "request_sha256": "a" * 64, "response_sha256": None,
                          "reason": "protected holdout access is denied"})
    store.append(campaign_id="campaign-1", event_id="revision-1", kind="CODE_REVISION",
                 payload={"revision_id": "candidate-v2", "parent_revision_id": "candidate-v1",
                          "diff_sha256": "b" * 64, "changed_paths": ["strategy.dsl"],
                          "rationale": "fix leakage in feature availability"})
    store.append(campaign_id="campaign-1", event_id="tests-1", kind="TEST_RUN",
                 payload={"revision_id": "candidate-v2", "suite_id": "leakage-regression",
                          "exit_code": 1, "stdout_sha256": "c" * 64, "stderr_sha256": "d" * 64,
                          "failure_reason": "future feature was available before publication"})
    store.append(campaign_id="campaign-1", event_id="reject-1", kind="REJECTION",
                 payload={"revision_id": "candidate-v2", "reason": "failed leakage regression"})

    reopened = CampaignTraceStore(path)
    ok, reason = reopened.verify("campaign-1")
    events = reopened.events("campaign-1")
    assert (ok, reason) == (True, "OK")
    assert [event["sequence"] for event in events] == list(range(5))
    assert events[-1]["payload"]["reason"] == "failed leakage regression"
    assert reopened.verify("other-campaign") == (True, "OK")


def test_event_id_is_idempotent_but_cannot_be_reused_for_different_content(tmp_path):
    store = CampaignTraceStore(tmp_path / "trace.sqlite3")
    payload = {"revision_id": "v1", "reason": "candidate violates frozen cost floor"}
    first = store.append(campaign_id="c", event_id="e", kind="REJECTION", payload=payload)
    retry = store.append(campaign_id="c", event_id="e", kind="REJECTION", payload=payload)
    assert first == retry
    with pytest.raises(CampaignTraceError, match="different trace event"):
        store.append(campaign_id="c", event_id="e", kind="REJECTION",
                     payload={"revision_id": "v1", "reason": "changed after the fact"})
    assert len(store.events("c")) == 1


def test_trace_rejects_unredacted_or_malformed_sensitive_event_payloads(tmp_path):
    store = CampaignTraceStore(tmp_path / "trace.sqlite3")
    with pytest.raises(CampaignTraceError, match="unredacted prompt secrets"):
        store.append(campaign_id="c", event_id="p", kind="PROMPT_CAPTURED",
                     payload={"purpose": "classify", "template_id": "v1",
                              "redacted_prompt": "secret", "contains_unredacted_secrets": True})
    with pytest.raises(CampaignTraceError, match="failure_reason"):
        store.append(campaign_id="c", event_id="t", kind="TEST_RUN",
                     payload={"revision_id": "v1", "suite_id": "suite", "exit_code": 1,
                              "stdout_sha256": "a" * 64, "stderr_sha256": "b" * 64})
    assert store.events("c") == []


def test_append_only_triggers_and_hash_chain_detect_storage_tampering(tmp_path):
    path = tmp_path / "trace.sqlite3"
    store = CampaignTraceStore(path)
    store.append(campaign_id="c", event_id="r", kind="REJECTION",
                 payload={"revision_id": "v1", "reason": "failed policy gate"})
    with sqlite3.connect(path) as con:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("UPDATE campaign_trace SET payload_json = '{}' WHERE campaign_id='c'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("DELETE FROM campaign_trace WHERE campaign_id='c'")

    with sqlite3.connect(path) as con:
        con.execute("DROP TRIGGER campaign_trace_no_update")
        con.execute("UPDATE campaign_trace SET payload_json = ? WHERE campaign_id='c'",
                    [json.dumps({"revision_id": "v1", "reason": "rewritten"})])
    assert store.verify("c") == (False, "event_hash_mismatch:0")


def test_research_campaign_actions_persist_and_rehydrate(tmp_path):
    path = tmp_path / "campaign.sqlite3"
    first_store = CampaignTraceStore(path)
    campaign = Campaign(trace_store=first_store, campaign_id="research-7")

    assert campaign.authorize("PLACE_ORDER") is False
    assert campaign.authorize("PROPOSE_DSL") is True
    assert campaign.verify_trace()

    reopened = Campaign(trace_store=CampaignTraceStore(path), campaign_id="research-7")
    assert reopened.events == campaign.events
    assert reopened.verify_trace()
    assert [event["kind"] for event in reopened.events] == ["TOOL_PERMISSION", "TOOL_PERMISSION"]
    assert reopened.authorize("READ_SECRET") is False
    assert Campaign(trace_store=CampaignTraceStore(path), campaign_id="research-7").events == (
        campaign.events + [reopened.events[-1]]
    )
