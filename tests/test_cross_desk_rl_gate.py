from decimal import Decimal

from financial_brain.learning.cross_desk_rl_gate import (
    CrossDeskEpisode,
    Desk,
    assess_cross_desk_rl_readiness,
    snapshot_digest,
)
from financial_brain.portfolio.canonical_ledger import (
    CanonicalPortfolioLedger,
    EventKind,
    PortfolioEvent,
)


AS_OF = "2026-12-01T09:00:00Z"
SHA = "a" * 64


def shared_ledger(path):
    ledger = CanonicalPortfolioLedger(path)
    for index, desk in enumerate(Desk, start=1):
        ledger.append(PortfolioEvent(
            account_id="paper-main", sleeve_id=desk.value, source_system="fixture",
            source_event_id=f"opening-{desk.value}", source_sha256=SHA,
            event_kind=EventKind.CASH_FLOW, occurred_at=AS_OF,
            cash_delta=Decimal("1000"), metadata={"cash_flow_type": "OPENING_BALANCE", "seq": index},
        ))
    return ledger


def episodes_for(ledger):
    snapshot = ledger.snapshot("paper-main", as_of=AS_OF)
    digest = snapshot_digest(snapshot)
    return tuple(CrossDeskEpisode(
        f"episode-{desk.value}", desk, Decimal("100"), Decimal("5"), Decimal("2"),
        Decimal("1000"), digest,
    ) for desk in Desk)


def test_cross_desk_rewards_use_one_after_cost_risk_capital_unit_and_shared_ledger(tmp_path):
    ledger = shared_ledger(tmp_path / "portfolio.sqlite")
    report = assess_cross_desk_rl_readiness(episodes=episodes_for(ledger), ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert report["status"] == "ELIGIBLE_FOR_RESEARCH_ONLY"
    assert report["reasons"] == []
    assert report["reward_unit"] == "AFTER_COST_RISK_CAPITAL_BPS"
    assert {row["normalized_after_cost_risk_reward_bps"] for row in report["normalized_rewards"]} == {"930.000"}
    assert report["broker_orders_authorized"] is False
    assert report["strategy_promotion_authorized"] is False


def test_missing_desk_or_unbound_snapshot_blocks_research(tmp_path):
    ledger = shared_ledger(tmp_path / "portfolio.sqlite")
    episodes = episodes_for(ledger)
    blocked = assess_cross_desk_rl_readiness(episodes=episodes[:-1], ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert blocked["status"] == "BLOCKED"
    assert "REWARD_NORMALIZATION_MUST_COVER_ALL_FIVE_DESKS" in blocked["reasons"]
    wrong = tuple(CrossDeskEpisode(row.episode_id, row.desk, row.gross_pnl_inr,
                                   row.execution_costs_inr, row.risk_penalty_inr,
                                   row.allocated_risk_capital_inr, "b" * 64) for row in episodes)
    blocked = assess_cross_desk_rl_readiness(episodes=wrong, ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert "EPISODES_NOT_BOUND_TO_COMMON_LEDGER_SNAPSHOT" in blocked["reasons"]


def test_missing_opening_cash_or_cross_desk_sleeves_blocks_gate(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "partial.sqlite")
    ledger.append(PortfolioEvent(
        account_id="paper-main", sleeve_id=Desk.SWING.value, source_system="fixture",
        source_event_id="opening-swing", source_sha256=SHA,
        event_kind=EventKind.CASH_FLOW, occurred_at=AS_OF,
        cash_delta=Decimal("1000"), metadata={"cash_flow_type": "OPENING_BALANCE"},
    ))
    snapshot = ledger.snapshot("paper-main", as_of=AS_OF)
    digest = snapshot_digest(snapshot)
    episodes = tuple(CrossDeskEpisode(f"e-{desk.value}", desk, 100, 1, 1, 1000, digest) for desk in Desk)
    report = assess_cross_desk_rl_readiness(episodes=episodes, ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert report["status"] == "BLOCKED"
    assert "COMMON_LEDGER_DESKS_MISSING:ETF,INTRADAY,MUTUAL_FUND,OPTIONS" in report["reasons"]


def test_shared_cash_events_without_opening_balance_are_not_validated(tmp_path):
    ledger = CanonicalPortfolioLedger(tmp_path / "no-opening.sqlite")
    for desk in Desk:
        ledger.append(PortfolioEvent(
            account_id="paper-main", sleeve_id=desk.value, source_system="fixture",
            source_event_id=f"flow-{desk.value}", source_sha256=SHA,
            event_kind=EventKind.CASH_FLOW, occurred_at=AS_OF, cash_delta=Decimal("1000"),
            metadata={"cash_flow_type": "DEPOSIT"},
        ))
    snapshot = ledger.snapshot("paper-main", as_of=AS_OF)
    digest = snapshot_digest(snapshot)
    episodes = tuple(CrossDeskEpisode(f"e-{desk.value}", desk, 100, 1, 1, 1000, digest) for desk in Desk)
    report = assess_cross_desk_rl_readiness(episodes=episodes, ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert "COMMON_LEDGER_OPENING_CASH_MISSING" in report["reasons"]


def test_corrupt_common_ledger_payload_hash_blocks_gate(tmp_path):
    ledger = shared_ledger(tmp_path / "portfolio.sqlite")
    with ledger._connection() as con:
        con.execute("DROP TRIGGER portfolio_events_no_update")
        event_json = con.execute("SELECT event_json FROM portfolio_events LIMIT 1").fetchone()[0]
        con.execute("UPDATE portfolio_events SET event_json=? WHERE sequence=1",
                    (event_json.replace('"cash_delta":"1000"', '"cash_delta":"900"'),))
    report = assess_cross_desk_rl_readiness(episodes=episodes_for(ledger), ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert report["status"] == "BLOCKED"
    assert "COMMON_LEDGER_EMPTY_OR_CORRUPT" in report["reasons"]


def test_reward_costs_can_exceed_gross_and_produce_negative_normalized_reward(tmp_path):
    ledger = shared_ledger(tmp_path / "portfolio.sqlite")
    rows = list(episodes_for(ledger))
    rows[0] = CrossDeskEpisode(rows[0].episode_id, rows[0].desk, 1, 3, 0, 100, rows[0].common_ledger_snapshot_sha256)
    report = assess_cross_desk_rl_readiness(episodes=tuple(rows), ledger=ledger,
                                            account_id="paper-main", as_of=AS_OF)
    assert report["normalized_rewards"][0]["normalized_after_cost_risk_reward_bps"] == "-200.00"
