from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from financial_brain.forward_edge.champion_challenger import (
    ChampionComparisonError,
    ChampionReplacementProtocol,
    ChampionReplacementProtocolStore,
    ComparisonSession,
    CostedPnl,
    compare_champion_to_frozen_family,
)


def _pnl(gross, *, capital=100_000, costs=10, source="a", schedule="b",
         snapshot="c", refusal="d", outcome_status="CLOSED", mark=None):
    snapshot_hash = snapshot if len(snapshot) == 64 else snapshot * 64
    refusal_hash = refusal if len(refusal) == 64 else refusal * 64
    amounts = ((None, None, None, None, None, None, None)
               if outcome_status == "UNRESOLVED" else (gross, 0, costs, 0, 0, 0, 0))
    return CostedPnl(capital, *amounts, source * 64, schedule * 64,
                     snapshot_hash, refusal_hash, outcome_status, mark)


def _rows(count=60, *, mismatch_capital=False, strong=True):
    result = []
    start = date(2026, 1, 1)
    for index in range(count):
        snapshot = f"{index + 100:064x}"
        champion = _pnl(100, source="c", snapshot=snapshot)
        challengers = {
            "challenger-positive": _pnl(500 if strong else 100, source="d", snapshot=snapshot),
            "challenger-weak": _pnl(110 if strong else 100, source="e", snapshot=snapshot),
        }
        if mismatch_capital and index == 0:
            challengers["challenger-weak"] = _pnl(110, capital=90_000, source="e", snapshot=snapshot)
        result.append(ComparisonSession(start + timedelta(days=index), champion, challengers))
    return tuple(result)


def _protocol(rows, *, expected_sessions=None, criterion="SUPERIORITY", margin=0.001,
              minimum_sessions=60):
    sessions = expected_sessions or tuple(row.session for row in rows)
    first = sessions[0]
    return ChampionReplacementProtocol(
        protocol_id="comparison-cohort-v1", champion_id="champion-v3",
        challenger_ids=("challenger-positive", "challenger-weak"),
        expected_sessions=sessions,
        first_eligible_at_utc=datetime(first.year, first.month, first.day, 9, 15, tzinfo=timezone.utc),
        cost_schedule_sha256="b" * 64, refusal_rules_sha256="d" * 64,
        criterion=criterion, margin=margin, expected_block_length=3,
        resamples=500, seed=5, minimum_sessions=minimum_sessions,
    )


def _compare(rows, *, expected_sessions=None, criterion="SUPERIORITY", margin=0.001,
             minimum_sessions=60):
    sessions = expected_sessions or tuple(row.session for row in rows)
    protocol = _protocol(rows, expected_sessions=sessions, criterion=criterion,
                         margin=margin, minimum_sessions=minimum_sessions)
    registered = datetime(sessions[0].year, sessions[0].month, sessions[0].day,
                          8, 0, tzinfo=timezone.utc)
    store = ChampionReplacementProtocolStore(Path(":memory:"), clock=lambda: registered)
    store.register(protocol)
    try:
        return compare_champion_to_frozen_family(
            champion_id="champion-v3", challenger_ids=("challenger-positive", "challenger-weak"),
            expected_sessions=sessions, rows=rows, protocol_store=store,
            protocol_id=protocol.protocol_id, expected_block_length=3,
            resamples=500, seed=5, minimum_sessions=minimum_sessions)
    finally:
        store.close()


def test_paired_equal_capital_after_cost_family_test_detects_frozen_challenger():
    report = _compare(_rows())
    assert report.aligned_capital
    assert report.minimum_sessions_met
    assert report.observed_best_net_delta > 0
    assert report.familywise_p_value <= 0.05
    assert report.status == "PREREGISTERED_SUPERIORITY_MARGIN_MET"
    assert not report.promotion_allowed
    assert report.protocol_id == "comparison-cohort-v1"
    assert len(report.protocol_sha256) == len(report.protocol_receipt_sha256) == 64
    assert report.protocol_registered_at_utc < report.first_eligible_at_utc
    assert report.replacement_criterion == "SUPERIORITY"
    assert report.replacement_margin == 0.001
    assert report.familywise_p_value <= 0.05
    assert len(report.simultaneous_lower_bounds) == 2
    assert any(bound > report.replacement_margin for _, bound in report.simultaneous_lower_bounds)
    assert len(report.market_snapshot_by_session) == report.sessions
    assert len({session for session, _ in report.market_snapshot_by_session}) == report.sessions
    assert len({digest for _, digest in report.market_snapshot_by_session}) == report.sessions
    assert report.refusal_rules_sha256 == "d" * 64
    assert report.cost_schedule_sha256 == "b" * 64
    assert len(report.report_hash) == 64


def test_no_net_improvement_or_insufficient_sessions_never_promotes():
    no_improvement = _compare(_rows(strong=False))
    assert no_improvement.observed_best_net_delta == 0
    assert no_improvement.status == "PREREGISTERED_MARGIN_NOT_MET"
    short_rows = _rows(20)
    too_short = _compare(short_rows)
    assert not too_short.minimum_sessions_met
    assert too_short.status == "INSUFFICIENT_SESSIONS"
    assert not too_short.promotion_allowed


def test_missing_sessions_or_unequal_capital_are_rejected():
    rows = _rows()
    with pytest.raises(ChampionComparisonError, match="every expected session"):
        _compare(rows[:-1], expected_sessions=tuple(row.session for row in rows))
    with pytest.raises(ChampionComparisonError, match="equal capital"):
        _compare(_rows(mismatch_capital=True))


def test_every_session_requires_same_frozen_candidate_family():
    rows = list(_rows())
    rows[0] = ComparisonSession(rows[0].session, rows[0].champion,
                                {"challenger-positive": _pnl(500)})
    with pytest.raises(ChampionComparisonError, match="complete frozen challenger family"):
        _compare(tuple(rows))


@pytest.mark.parametrize(("field", "expected"), [
    ("market_snapshot_sha256", "same market snapshot"),
    ("refusal_rules_sha256", "identical refusal rules"),
    ("cost_schedule_sha256", "same cost schedule"),
])
def test_comparison_rejects_different_market_snapshot_cost_or_refusal_identity(field, expected):
    rows = list(_rows())
    pnl = rows[0].challengers["challenger-weak"]
    changed = {**pnl.__dict__}
    changed[field] = "f" * 64
    rows[0] = ComparisonSession(rows[0].session, rows[0].champion,
                                {**rows[0].challengers,
                                 "challenger-weak": CostedPnl(**changed)})
    with pytest.raises(ChampionComparisonError, match=expected):
        _compare(tuple(rows))


def test_costed_performance_uses_all_fees_and_requires_source_hashes():
    assert _pnl(100, costs=150).net_pnl == -50
    assert _pnl(100, costs=150).net_return < 0
    with pytest.raises(ChampionComparisonError, match="cost schedule source"):
        CostedPnl(100, 10, 0, 1, 0, 0, 0, 0, "a" * 64, "bad", "c" * 64, "d" * 64)


def test_cash_days_remain_in_the_paired_denominator():
    rows = list(_rows())
    row = rows[0]
    rows[0] = ComparisonSession(row.session,
                                _pnl(0, costs=0, source="c", snapshot=f"{100:064x}", outcome_status="CASH"),
                                {candidate: _pnl(0, costs=0, source=source, snapshot=f"{100:064x}",
                                                outcome_status="CASH")
                                 for candidate, source in (("challenger-positive", "d"),
                                                           ("challenger-weak", "e"))})
    report = _compare(tuple(rows))
    assert report.sessions == report.paired_sessions == 60
    assert dict(report.cash_session_counts) == {"champion-v3": 1,
                                                "challenger-positive": 1,
                                                "challenger-weak": 1}


def test_unresolved_positions_stay_in_report_and_withhold_inference_authority():
    rows = list(_rows())
    row = rows[0]
    rows[0] = ComparisonSession(row.session,
                                _pnl(0, source="c", snapshot=f"{100:064x}",
                                     outcome_status="UNRESOLVED"),
                                row.challengers)
    report = _compare(tuple(rows))
    assert report.sessions == 60
    assert report.paired_sessions == 59
    assert report.unresolved_session_ids == (row.session.isoformat(),)
    assert dict(report.unresolved_by_strategy) == {"champion-v3": 1,
                                                   "challenger-positive": 0,
                                                   "challenger-weak": 0}
    assert report.status == "INCOMPLETE_UNRESOLVED_POSITIONS"
    assert not report.promotion_allowed


def test_open_position_requires_a_mark_digest_and_is_counted_with_mark_evidence():
    rows = list(_rows())
    row = rows[0]
    snapshot = f"{100:064x}"
    rows[0] = ComparisonSession(
        row.session,
        _pnl(100, source="c", snapshot=snapshot, outcome_status="MARKED_OPEN", mark="f" * 64),
        {candidate: _pnl(100, source=source, snapshot=snapshot,
                         outcome_status="MARKED_OPEN", mark="f" * 64)
         for candidate, source in (("challenger-positive", "d"), ("challenger-weak", "e"))},
    )
    report = _compare(tuple(rows))
    assert report.paired_sessions == 60
    assert all(status == "MARKED_OPEN" and mark == "f" * 64
               for session, _, status, mark in report.position_outcomes if session == row.session.isoformat())
    with pytest.raises(ChampionComparisonError, match="require a mark source SHA-256"):
        _pnl(100, outcome_status="MARKED_OPEN")


def test_unresolved_or_cash_rows_cannot_smuggle_invented_returns():
    with pytest.raises(ChampionComparisonError, match="unresolved outcomes cannot carry invented P&L"):
        CostedPnl(100, 10, 0, 0, 0, 0, 0, 0, "a" * 64, "b" * 64,
                  "c" * 64, "d" * 64, "UNRESOLVED")
    with pytest.raises(ChampionComparisonError, match="cash sessions must record zero"):
        _pnl(100, outcome_status="CASH")


def test_registered_superiority_margin_controls_result_and_noninferiority_is_explicit():
    strong = _compare(_rows(), margin=0.01)
    assert strong.status == "PREREGISTERED_MARGIN_NOT_MET"
    assert not strong.promotion_allowed
    noninferior = _compare(_rows(strong=False), criterion="NON_INFERIORITY", margin=0.001)
    assert noninferior.status == "PREREGISTERED_NON_INFERIORITY_MARGIN_MET"
    assert noninferior.simultaneous_lower_bounds


def test_protocol_store_is_immutable_idempotent_and_rejects_late_registration(tmp_path):
    rows = _rows()
    protocol = _protocol(rows)
    before = datetime(2025, 12, 31, 8, tzinfo=timezone.utc)
    store = ChampionReplacementProtocolStore(tmp_path / "protocols.sqlite", clock=lambda: before)
    first = store.register(protocol)
    assert store.register(protocol) == first
    assert store.get(protocol.protocol_id) == first
    assert store.verify()
    changed = ChampionReplacementProtocol(**{**protocol.__dict__, "margin": 0.02})
    with pytest.raises(ChampionComparisonError, match="protocol ID is immutable"):
        store.register(changed)
    store.close()

    late = ChampionReplacementProtocolStore(
        tmp_path / "late.sqlite", clock=lambda: protocol.first_eligible_at_utc)
    with pytest.raises(ChampionComparisonError, match="registered before the cohort starts"):
        late.register(protocol)
    assert late.verify()
    late.close()
