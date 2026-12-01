import json
from datetime import datetime, timezone

from financial_brain.forward_edge.champion_governance import ChampionGovernanceStore, ChampionPolicy
from financial_brain.paper import intraday as I
from financial_brain.paper.intraday_runner import (
    apply_champion_financial_breach,
    apply_champion_operational_breach,
)


def test_live_paper_loss_latch_durably_demotes_champion_with_snapshot_evidence(tmp_path):
    engine = I.DayEngine("2026-10-06", strategies=("ORB",), require_observed_quote=True,
                         max_daily_loss_inr=1, max_drawdown_inr=100)
    engine.add_symbol("X", 100.0)
    engine.set_opening("X", open_px=100.0, or_hi=101.0, or_lo=99.0)
    engine.on_price("X", datetime(2026, 10, 6, 9, 40), 101.5, bid=101.45, ask=101.55)
    closed = engine.on_price("X", datetime(2026, 10, 6, 9, 41), 98.9,
                             bid=98.85, ask=98.95)
    assert closed and closed[0].exit_reason == "stop"
    assert engine.financial_breach_trigger == "DAILY_LOSS_LIMIT"
    snapshot = engine.financial_safety_snapshot
    assert snapshot is not None

    store = ChampionGovernanceStore(tmp_path / "champion.sqlite")
    safe = ChampionPolicy("safe-policy", "a" * 64, 0.01, 0.10)
    store.initialize(safe, now=datetime(2026, 11, 16, 4, tzinfo=timezone.utc))
    state = apply_champion_financial_breach(
        store, plan_id="paper-plan-1", trigger=engine.financial_breach_trigger,
        snapshot=snapshot, data_permission_sha256="b" * 64,
        now=datetime(2026, 11, 16, 5, tzinfo=timezone.utc))
    assert state.execution_mode == "SAFE_HOLD" and not state.entries_allowed
    event = store.events()[-1]
    assert event["trigger"] == "DAILY_LOSS_LIMIT"
    assert event["evidence_manifest_sha256"] != snapshot["snapshot_sha256"]
    assert len(event["evidence_manifest_sha256"]) == 64

    # A repeat callback after a retry/restart is idempotent for the same frozen breach.
    repeated = apply_champion_financial_breach(
        store, plan_id="paper-plan-1", trigger=engine.financial_breach_trigger,
        snapshot=snapshot, data_permission_sha256="b" * 64,
        now=datetime(2026, 11, 16, 6, tzinfo=timezone.utc))
    assert repeated.event_sha256 == state.event_sha256
    assert len(store.events()) == 2
    store.close()


def test_champion_governance_cli_initializes_only_safe_hold_and_reports_it(tmp_path, capsys):
    from financial_brain.cli import main

    safe_policy = {
        "schema": "fb.champion-safe-policy.v1", "strategy_id": "safe",
        "model_sha256": "a" * 64, "max_risk_fraction": 0.01,
        "capital_fraction": 0.10, "live_release_sha256": "0" * 64,
    }
    source = tmp_path / "safe-policy.json"
    source.write_text(json.dumps(safe_policy), encoding="utf-8")
    database = tmp_path / "champion.sqlite"
    assert main(["champion-governance", "init", "--db", str(database),
                 "--safe-policy-file", str(source)]) == 0
    initialized = json.loads(capsys.readouterr().out)
    assert initialized["state"]["execution_mode"] == "SAFE_HOLD"
    assert not initialized["state"]["entries_allowed"]
    assert main(["champion-governance", "status", "--db", str(database)]) == 0
    current = json.loads(capsys.readouterr().out)
    assert current["transition_count"] == 1


def test_live_runner_fails_before_quote_poll_when_governance_store_is_uninitialized(tmp_path):
    from datetime import datetime

    from financial_brain.forward_edge.champion_governance import ChampionGovernanceStore
    from financial_brain.paper.intraday_runner import run_live

    store = ChampionGovernanceStore(tmp_path / "uninitialized.sqlite")
    requested = []
    permission = {
        "source_id": "KITE_CONNECT_READ_ONLY", "use": "PAPER_SIMULATION",
        "status": "USE_ALLOWED", "effective_from": "2026-01-01",
        "effective_through": None, "evidence_ref": "test", "reviewer": "test",
    }
    result = run_live(
        quote_fn=lambda *_args: requested.append(True),
        now_fn=lambda: datetime(2026, 11, 17, 9, 10, tzinfo=timezone.utc),
        path=tmp_path / "paper.duckdb", data_permission=permission,
        champion_governance_store=store)
    assert result["status"] == "champion_governance_blocked"
    assert result["quote_requests"] == 0 and requested == []
    store.close()


def test_operational_outage_rollback_is_evidence_bound_and_idempotent(tmp_path):
    store = ChampionGovernanceStore(tmp_path / "operational.sqlite")
    safe = ChampionPolicy("safe", "a" * 64, 0.02, 0.2)
    store.initialize(safe, now=datetime(2026, 11, 16, 4, tzinfo=timezone.utc))
    evidence = "c" * 64
    state = apply_champion_operational_breach(
        store, plan_id="paper-plan-outage", trigger="OUTAGE", evidence_sha256=evidence,
        now=datetime(2026, 11, 16, 5, tzinfo=timezone.utc))
    assert state.execution_mode == "SAFE_HOLD" and not state.entries_allowed
    assert store.events()[-1]["trigger"] == "OUTAGE"
    assert store.events()[-1]["evidence_manifest_sha256"] == evidence
    repeated = apply_champion_operational_breach(
        store, plan_id="paper-plan-outage", trigger="OUTAGE", evidence_sha256=evidence,
        now=datetime(2026, 11, 16, 6, tzinfo=timezone.utc))
    assert repeated.event_sha256 == state.event_sha256
    assert len(store.events()) == 2
    store.close()


def test_operational_rollback_rejects_invalid_hash_and_trigger(tmp_path):
    import pytest

    store = ChampionGovernanceStore(tmp_path / "invalid-operational.sqlite")
    store.initialize(ChampionPolicy("safe", "a" * 64, 0.01, 0.1),
                     now=datetime(2026, 11, 16, 4, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="lowercase evidence"):
        apply_champion_operational_breach(
            store, plan_id="paper-plan", trigger="OUTAGE", evidence_sha256="bad",
            now=datetime(2026, 11, 16, 5, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="unsupported"):
        apply_champion_operational_breach(
            store, plan_id="paper-plan", trigger="DAILY_LOSS_LIMIT", evidence_sha256="c" * 64,
            now=datetime(2026, 11, 16, 5, tzinfo=timezone.utc))
    store.close()
