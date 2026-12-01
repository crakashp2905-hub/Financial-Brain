from datetime import date, datetime, timedelta
import base64
from dataclasses import replace
import json
import tempfile
from pathlib import Path

import duckdb
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from financial_brain.paper import intraday_runner as R
from financial_brain.providers import kite_data as KD
from financial_brain.ingest import quote_archive as QA
from financial_brain.forward_edge.approvals import Approval, ApprovalReceiptStore, approval_signed_payload
from financial_brain.forward_edge.data_permissions import DataPermission
from financial_brain.paper.capability_admission import CapabilityStatus, InstrumentCapabilityEvidence
from financial_brain.forward_edge.operational_authorization import (
    PaperOperationalPlan, REQUIRED_EMERGENCY_ACTIONS,
)


class Clock:
    def __init__(self, start):
        self.t = start

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)


def test_forward_archive_replay_reads_local_quotes_and_research_without_kite_calls(monkeypatch):
    day = date(2026, 11, 13)
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix=".pe27-") as directory:
        root = Path(directory)
        quote_path, research_path, ledger_path = (root / "quotes.duckdb", root / "research.duckdb",
                                                  root / "paper.duckdb")
        quote_con = QA.connect(quote_path)
        for minute in range(360):
            ts = datetime(2026, 11, 13, 9, 15) + timedelta(minutes=minute)
            px = price_at(ts)
            QA.store(quote_con, ts, {"NSE:INFY": {"last_price": px, "volume": minute + 1,
                                                    "ohlc": {"open": 100.0, "high": px + .1,
                                                             "low": px - .1, "close": px}}})
        quote_con.close()
        with duckdb.connect(str(research_path)) as con:
            con.execute("CREATE TABLE adjusted_prices (ticker VARCHAR, business_date DATE, close_adj DOUBLE)")
            con.execute("INSERT INTO adjusted_prices VALUES ('INFY', '2026-11-12', 99.0)")
            con.execute("CREATE TABLE index_levels_canonical (index_name VARCHAR, variant VARCHAR, "
                        "business_date DATE, close_level DOUBLE)")
        monkeypatch.setattr(R, "universe", lambda n, *, research_path: [{"tradingsymbol": "INFY", "adv": 1e8}])
        monkeypatch.setattr(R, "REPORTS", root / "reports")
        monkeypatch.setattr(R, "daily_view", lambda **kwargs: (None, None, None))
        monkeypatch.setattr(R, "daily_up", lambda day, **kwargs: None)
        monkeypatch.setattr(KD, "candles", lambda *_args, **_kwargs: pytest.fail("network candle API called"))
        monkeypatch.setattr(KD, "instruments", lambda *_args, **_kwargs: pytest.fail("network instrument API called"))
        result = R.run_archive_replay(day, n=1, quote_archive_path=quote_path,
                                      research_path=research_path, ledger_path=ledger_path,
                                      cohort="local-fixture")
        assert result["day"] == day.isoformat()
        assert result["status"] == "complete" and result["symbols"] == 1
        assert result["data_source"] == "LOCAL_KITE_QUOTE_ARCHIVE"
        assert result["network_access"] is False and result["broker_orders"] is False
        actual_ledger = next(root.glob("paper-local-fixture-*.duckdb"))
        with duckdb.connect(str(actual_ledger), read_only=True) as con:
            recorded = con.execute("SELECT status, symbols, note FROM runs WHERE day=? AND mode='replay'",
                                    [day.isoformat()]).fetchone()
        assert recorded[0:2] == ("complete", 1)
        assert recorded[2].startswith("ARCHIVE_REPLAY_SHA256:")

        original_replay = R.run_replay
        monkeypatch.setattr(R, "run_replay", lambda *_args, **_kwargs: pytest.fail(
            "identical cohort/date must use verification-only path"))
        verified = R.run_archive_replay(day, n=1, quote_archive_path=quote_path,
                                        research_path=research_path, ledger_path=ledger_path,
                                        cohort="local-fixture")
        assert verified["status"] == "verified_existing" and verified["verification_only"] is True
        with QA.connect(quote_path) as con:
            con.execute("UPDATE quotes SET ltp=ltp + 0.01 WHERE symbol='INFY' AND CAST(ts AS DATE)=?", [day])
        with pytest.raises(ValueError, match="new cohort identifier"):
            R.run_archive_replay(day, n=1, quote_archive_path=quote_path,
                                 research_path=research_path, ledger_path=ledger_path,
                                 cohort="local-fixture")
        monkeypatch.setattr(R, "run_replay", original_replay)
        new_version = R.run_archive_replay(day, n=1, quote_archive_path=quote_path,
                                           research_path=research_path, ledger_path=ledger_path,
                                           cohort="local-fixture-v2")
        assert new_version["status"] == "complete" and new_version["verification_only"] is False


def price_at(t):
    m = t.hour * 60 + t.minute
    if m < 570:
        return 100.0
    if m < 580:
        return 100.5
    if m < 600:
        return 101.6          # breaks above the 101 range high -> ORB long
    return 107.1              # beyond the 2R target after ask-side entry pricing


def fake_quotes(clock, day="2026-10-06", traded=True):
    def q(symbols, kind):
        px = price_at(clock.t)
        hi = max(101.0, px) if clock.t.hour * 60 + clock.t.minute >= 570 else 101.0
        return {s: {"last_price": px, "last_trade_time": f"{day} 09:20:00" if traded else "2026-10-01 15:29:59",
                    "depth": {"buy": [{"price": px - 0.05, "quantity": 10_000}],
                              "sell": [{"price": px + 0.05, "quantity": 10_000}]},
                    "ohlc": {"open": 100.0, "high": hi if clock.t.hour * 60 + clock.t.minute > 570 else 101.0,
                             "low": 99.0, "close": 100.0}} for s in symbols}
    return q


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "universe", lambda n=200: [{"tradingsymbol": "X", "adv": 5e9}])
    monkeypatch.setattr(R, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(R, "daily_view", lambda **kw: (None, None, None))      # never touch the research database
    monkeypatch.setattr(R, "daily_up", lambda d: None)                     # nor for the daily trend
    from financial_brain.ingest import quote_archive as QA
    monkeypatch.setattr(QA, "PATH", tmp_path / "quotes.duckdb")          # nor the real quote archive
    run_live = R.run_live
    test_permission = {"source_id": "KITE_CONNECT_READ_ONLY", "use": "PAPER_SIMULATION",
                       "status": "USE_ALLOWED", "effective_from": "2026-01-01",
                       "effective_through": None, "evidence_ref": "tests/synthetic-feed",
                       "reviewer": "test-fixture"}

    private_key = Ed25519PrivateKey.from_private_bytes(b"\x23" * 32)
    public_key = private_key.public_key().public_bytes_raw()

    def run_live_with_permission(*args, **kwargs):
        kwargs.setdefault("data_permission", test_permission)
        now_fn = kwargs.get("now_fn") or getattr(kwargs.get("clock"), "now", None)
        current = now_fn() if now_fn else datetime.now(R.IST)
        if current.time() > R.CLOSE or current.weekday() >= 5:
            return run_live(*args, **kwargs)
        run_path = kwargs.get("path", R.LEDGER)
        strategies = kwargs.get("strategies", R.I.STRATEGIES)
        rules = kwargs.get("rules")
        cohort = kwargs.get("cohort")
        n = kwargs.get("n", R.UNIVERSE_SIZE)
        poll = kwargs.get("poll", R.POLL_SECONDS)
        selected_path, _fingerprint = R.cohort_path(run_path, cohort, strategies, rules)
        universe_rows = R.universe(n)
        symbols = [row["tradingsymbol"] for row in universe_rows]
        permission = DataPermission.from_dict(kwargs["data_permission"])
        evidence_by_key = {
            (symbol, required, permission.source_id): InstrumentCapabilityEvidence(
                symbol, required, permission.source_id, "a" * 64,
                f"test-instrument-capability.json#{symbol}#{required}", CapabilityStatus.VERIFIED,
                date(2026, 1, 1), None, "test-fixture",
            )
            for capability in R._intraday_capability_requirements(strategies, rules)
            for symbol in symbols
            for required in capability.requires
        }
        evidence = tuple(evidence_by_key.values())
        kwargs.setdefault("instrument_capability_evidence", tuple(row.as_dict() for row in evidence))
        context = R.live_operational_context(
            day=current.date().isoformat(), n=n, poll=poll, strategies=strategies, rules=rules,
            cohort=cohort, permission=permission, symbols=symbols, ledger_path=selected_path,
            capability_evidence=evidence)
        if "operational_plan" not in kwargs:
            start = datetime.combine(current.date(), R.OPEN, R.IST)
            end = datetime.combine(current.date(), R.CLOSE, R.IST)
            plan = PaperOperationalPlan(
                plan_id=f"test-plan-{context['session_id']}", session_id=context["session_id"],
                run_config_sha256=context["run_config_sha256"], strategy_id="test-intraday",
                strategy_sha256=context["strategy_sha256"], capital_source_kind="PAPER_LEDGER",
                capital_source_id="test-capital", capital_source_sha256="b" * 64,
                capital_available_inr=1_000_000, capital_evidence_available_at_utc=start - timedelta(hours=2),
                capital_evidence_expires_at_utc=end + timedelta(hours=1), allocated_capital_inr=1_000_000,
                max_loss_per_trade_inr=2_500, max_daily_loss_inr=10_000, max_drawdown_inr=50_000,
                freeze_at_utc=start - timedelta(minutes=10), session_start_utc=start,
                session_end_utc=end, emergency_runbook_id="test-runbook",
                emergency_runbook_sha256="c" * 64, emergency_actions=REQUIRED_EMERGENCY_ACTIONS)
            kwargs["operational_plan"] = plan
        else:
            plan = kwargs["operational_plan"]
        if kwargs.get("champion_governance_store") is not None:
            plan = replace(plan, max_loss_per_trade_inr=100,
                           max_daily_loss_inr=100, max_drawdown_inr=200)
            kwargs["operational_plan"] = plan
        approval_path = selected_path.with_name(f"{selected_path.stem}-operational-approvals.sqlite")
        store = ApprovalReceiptStore(approval_path, trusted_actor_keys={"test-intraday-owner": public_key})
        try:
            if store.find(kind="PAPER_SESSION_OPERATIONS", subject=plan.plan_id,
                          scope_sha256=plan.scope_sha256, now=max(current, plan.session_start_utc)) is None:
                unsigned = Approval("PAPER_SESSION_OPERATIONS", plan.plan_id, plan.scope_sha256,
                                    "test-intraday-owner", "human", plan.freeze_at_utc + timedelta(minutes=1),
                                    plan.session_end_utc + timedelta(minutes=30), "TEST-INTRADAY-OPS")
                signed = replace(unsigned, signature_b64=base64.b64encode(
                    private_key.sign(approval_signed_payload(unsigned))).decode("ascii"))
                store.append(signed, now=max(current, plan.session_start_utc))
        finally:
            store.close()
        kwargs.setdefault("operational_approval_path", approval_path)
        kwargs.setdefault("operational_actor_keys", {"test-intraday-owner": public_key})
        return run_live(*args, **kwargs)

    monkeypatch.setattr(R, "run_live", run_live_with_permission)
    return tmp_path


def test_live_kite_runner_blocks_missing_permission_before_quote_request(monkeypatch, tmp_path):
    clock = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    requested = []
    result = R.run_live(quote_fn=lambda *_args: requested.append(True), now_fn=clock.now,
                        path=tmp_path / "must-not-create.duckdb")
    assert result["status"] == "rights_blocked"
    assert result["quote_requests"] == 0 and requested == []
    assert result["broker_orders"] is False


def test_live_kite_runner_blocks_missing_instrument_capability_evidence_before_quotes(monkeypatch, tmp_path):
    monkeypatch.setattr(R, "universe", lambda n=200: [{"tradingsymbol": "X", "adv": 5e9}])
    permission = DataPermission.from_dict({"source_id": "KITE_CONNECT_READ_ONLY", "use": "PAPER_SIMULATION",
                                           "status": "USE_ALLOWED", "effective_from": "2026-01-01",
                                           "effective_through": None, "evidence_ref": "test", "reviewer": "test"})
    clock = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    requested = []
    result = R.run_live(quote_fn=lambda *_args: requested.append(True), now_fn=clock.now,
                        path=tmp_path / "missing-capabilities.duckdb", data_permission=permission,
                        instrument_capability_evidence=())
    assert result["status"] == "capability_blocked"
    assert result["quote_requests"] == 0 and requested == []
    assert result["broker_orders"] is False


def test_live_kite_runner_requires_signed_ops_plan_before_creating_ledger_or_requesting_quotes(monkeypatch, tmp_path):

    monkeypatch.setattr(R, "universe", lambda n=200: [{"tradingsymbol": "X", "adv": 5e9}])
    permission = DataPermission.from_dict({"source_id": "KITE_CONNECT_READ_ONLY", "use": "PAPER_SIMULATION",
                                           "status": "USE_ALLOWED", "effective_from": "2026-01-01",
                                           "effective_through": None, "evidence_ref": "test", "reviewer": "test"})
    clock = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    requested = []
    ledger_path = tmp_path / "must-not-create.duckdb"
    result = R.run_live(quote_fn=lambda *_args: requested.append(True), now_fn=clock.now,
                        path=ledger_path, data_permission=permission,
                        instrument_capability_evidence=(InstrumentCapabilityEvidence(
                            "X", "OHLCV", permission.source_id, "a" * 64, "test#X#OHLCV",
                            CapabilityStatus.VERIFIED, date(2026, 1, 1), None, "test-fixture"),
                            InstrumentCapabilityEvidence(
                                "X", "quotes", permission.source_id, "a" * 64, "test#X#quotes",
                                CapabilityStatus.VERIFIED, date(2026, 1, 1), None, "test-fixture"),))
    assert result["status"] == "operational_authorization_blocked"
    assert result["quote_requests"] == 0 and requested == []
    assert not ledger_path.exists()


def test_a_live_day_opens_on_the_breakout_takes_the_target_and_writes_the_ledger(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    out = R.run_live(quote_fn=fake_quotes(c), now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb")
    assert out["status"] == "complete"
    con = R.ledger(setup / "l.duckdb")
    rows = con.execute("SELECT strategy, side, exit_reason, mode FROM trades").fetchall()
    assert ("ORB", "long", "target", "live") in rows
    note = json.loads(con.execute("SELECT note FROM runs WHERE day=? AND mode='live'",
                                 ["2026-10-06"]).fetchone()[0])
    admission = note["paper_capability_admission"]
    assert {row["decision"] for row in admission["decisions"]} == {"ADMITTED"}
    assert {row["capability"] for row in admission["instrument_capability_evidence"]} == {"OHLCV", "quotes"}
    assert len(admission["evidence_sha256"]) == 64
    assert (setup / "reports" / "2026-10-06-live.md").exists()


def test_live_loss_breach_demotes_initialized_champion_store_to_safe_hold(setup):
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from financial_brain.forward_edge.approvals import Approval
    from financial_brain.forward_edge.champion_governance import (
        ChampionGovernanceStore, ChampionPolicy,
    )
    from financial_brain.forward_edge.custody import Receipt, TrustRoot, receipt_message
    now = datetime(2026, 11, 17, 9, 10, tzinfo=R.IST)
    clock = Clock(now)
    path = setup / "governed-live.duckdb"

    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw)
    root = TrustRoot("timestamp-provider", "key-1", base64.b64encode(public).decode())
    manifest = "d" * 64
    decision_at = now - timedelta(minutes=10)
    anchored_at = now - timedelta(minutes=9)
    receipt = Receipt("timestamp-provider", "key-1", manifest, anchored_at,
                      base64.b64encode(private.sign(receipt_message(
                          "timestamp-provider", "key-1", manifest, anchored_at))).decode())
    governance = ChampionGovernanceStore(setup / "champion.sqlite")
    safe = ChampionPolicy("safe", "a" * 64, 0.02, 0.2)
    governance.initialize(safe, now=now - timedelta(minutes=20))
    candidate = ChampionPolicy("test-intraday", "e" * 64, 0.01, 0.1)
    strategy_approval = Approval("STRATEGY_ENROLLMENT", candidate.strategy_id,
        candidate.digest(), "test-owner", "human", now - timedelta(minutes=2),
        now + timedelta(hours=1))
    capital_approval = Approval("CAPITAL", candidate.strategy_id, candidate.digest(),
        "test-owner", "human", now - timedelta(minutes=2), now + timedelta(hours=1))
    governance.change_paper_champion(
        transition_id="approve-live-champion", policy=candidate, transition_type="PROMOTION",
        reason="test exact approved paper strategy", strategy_approval=strategy_approval,
        capital_approval=capital_approval, evidence_manifest_sha256=manifest,
        decision_at=decision_at, earliest_entry_at=datetime.combine(now.date(), R.OPEN, R.IST), receipt=receipt,
        trust_roots={("timestamp-provider", "key-1"): root}, now=now)

    def loss_quotes(symbols, _kind):
        minute = clock.t.hour * 60 + clock.t.minute
        price = 100.0 if minute < 570 else 100.5 if minute < 580 else 101.6 if minute == 580 else 98.8
        high = 101.0 if minute < 570 else max(101.0, price)
        return {symbol: {
            "last_price": price,
            "last_trade_time": clock.t.strftime("%Y-%m-%d %H:%M:%S"),
            "depth": {"buy": [{"price": price - 0.05, "quantity": 10_000}],
                      "sell": [{"price": price + 0.05, "quantity": 10_000}]},
            "ohlc": {"open": 100.0, "high": high, "low": 99.0, "close": price},
        } for symbol in symbols}

    try:
        result = R.run_live(quote_fn=loss_quotes, now_fn=clock.now, sleep_fn=clock.sleep,
                            path=path, n=1, poll=300,
                            champion_governance_store=governance)
        assert result["status"] == "complete", result
        rollback = result["champion_governance_rollback"]
        assert rollback["status"] == "SAFE_HOLD"
        assert governance.state().execution_mode == "SAFE_HOLD"
        assert not governance.state().entries_allowed
        assert governance.events()[-1]["trigger"] == "DAILY_LOSS_LIMIT"
        assert governance.events()[-1]["evidence_manifest_sha256"] == rollback["snapshot_sha256"]
        trade = R.ledger(path).execute(
            "SELECT exit_reason, net_pnl FROM trades WHERE mode='live'").fetchone()
        assert trade[0] == "stop" and trade[1] < -100
    finally:
        governance.close()


def test_repeated_kite_quote_failure_demotes_active_champion_with_feed_evidence(setup):
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from financial_brain.forward_edge.champion_governance import (
        ChampionGovernanceStore, ChampionPolicy,
    )
    from financial_brain.forward_edge.custody import Receipt, TrustRoot, receipt_message

    now = datetime(2026, 11, 17, 9, 10, tzinfo=R.IST)
    clock = Clock(now)
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw)
    root = TrustRoot("timestamp-provider", "key-1", base64.b64encode(public).decode())
    manifest = "f" * 64
    decision_at, anchored_at = now - timedelta(minutes=10), now - timedelta(minutes=9)
    receipt = Receipt("timestamp-provider", "key-1", manifest, anchored_at,
                      base64.b64encode(private.sign(receipt_message(
                          "timestamp-provider", "key-1", manifest, anchored_at))).decode())
    governance = ChampionGovernanceStore(setup / "outage-champion.sqlite")
    safe = ChampionPolicy("safe", "a" * 64, 0.02, 0.2)
    governance.initialize(safe, now=now - timedelta(minutes=20))
    candidate = ChampionPolicy("test-intraday", "e" * 64, 0.01, 0.1)
    strategy_approval = Approval("STRATEGY_ENROLLMENT", candidate.strategy_id,
        candidate.digest(), "test-owner", "human", now - timedelta(minutes=2),
        now + timedelta(hours=1))
    capital_approval = Approval("CAPITAL", candidate.strategy_id, candidate.digest(),
        "test-owner", "human", now - timedelta(minutes=2), now + timedelta(hours=1))
    governance.change_paper_champion(
        transition_id="approve-outage-champion", policy=candidate, transition_type="PROMOTION",
        reason="test approved paper strategy before outage", strategy_approval=strategy_approval,
        capital_approval=capital_approval, evidence_manifest_sha256=manifest,
        decision_at=decision_at, earliest_entry_at=datetime.combine(now.date(), R.OPEN, R.IST),
        receipt=receipt, trust_roots={("timestamp-provider", "key-1"): root}, now=now)

    try:
        result = R.run_live(
            quote_fn=lambda *_args: (_ for _ in ()).throw(RuntimeError("synthetic Kite outage")),
            now_fn=clock.now, sleep_fn=clock.sleep,
            path=setup / "outage-paper.duckdb", n=1,
            max_failures=1, champion_governance_store=governance)
        assert result["status"] == "aborted", result
        rollback = result["champion_governance_rollback"]
        assert rollback["status"] == "SAFE_HOLD" and rollback["trigger"] == "OUTAGE"
        assert governance.state().execution_mode == "SAFE_HOLD"
        assert not governance.state().entries_allowed
        event = governance.events()[-1]
        assert event["trigger"] == "OUTAGE"
        assert event["evidence_manifest_sha256"] == rollback["evidence_manifest_sha256"]
        assert len(event["evidence_manifest_sha256"]) == 64
    finally:
        governance.close()


def test_live_view_tracks_open_then_closed_trades_without_a_database_reader(setup):
    from financial_brain.paper.live_view import view_path
    c = Clock(datetime(2026, 10, 6, 9, 29, tzinfo=R.IST))
    times = iter([(9, 30), (9, 40), (10, 0), (15, 31)])
    snapshots = []
    path = setup / "viewer.duckdb"

    def advance(seconds):
        snapshots.append(view_path(path).read_text(encoding="utf-8"))
        hour, minute = next(times)
        c.t = c.t.replace(hour=hour, minute=minute)

    out = R.run_live(quote_fn=fake_quotes(c), now_fn=c.now, sleep_fn=advance, path=path)
    assert out["status"] == "complete"
    assert any("1 / 0" in s for s in snapshots)
    assert any("0 / 1" in s for s in snapshots)
    assert "Session complete" in view_path(path).read_text(encoding="utf-8")


def test_a_holiday_is_detected_and_the_run_ends_quietly(setup):
    c = Clock(datetime(2026, 10, 2, 9, 10, tzinfo=R.IST))
    out = R.run_live(quote_fn=fake_quotes(c, day="2026-10-02", traded=False), now_fn=c.now, sleep_fn=c.sleep,
                     path=setup / "l.duckdb")
    assert out["status"] == "closed"
    assert R.ledger(setup / "l.duckdb").execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0


def test_a_failing_feed_aborts_after_the_limit_rather_than_spinning_all_day(setup):
    c = Clock(datetime(2026, 10, 6, 9, 20, tzinfo=R.IST))

    def broken(symbols, kind):
        raise RuntimeError("token expired")
    out = R.run_live(quote_fn=broken, now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb",
                     max_failures=5, poll=30)
    assert out["status"] == "aborted" and "token expired" in out["why"]
    assert out["feed_health"]["status"] == "STALE"
    assert out["feed_health"]["decision_status"] == "NO_TRADE"
    assert out["feed_health"]["poll_attempts"] == out["feed_health"]["failed_polls"] == 5
    assert out["feed_health"]["dropped_packet_count"] is None
    note = R.ledger(setup / "l.duckdb").execute(
        "SELECT note FROM runs WHERE mode = 'live'").fetchone()[0]
    assert '"decision_status":"NO_TRADE"' in note
    assert '"failed_polls":5' in note


def test_missing_session_retries_then_resumes_without_aborting(setup):
    c = Clock(datetime(2026, 10, 6, 9, 27, tzinfo=R.IST))
    quotes = fake_quotes(c)
    attempts = 0

    def late_login(symbols, kind):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise KD.KiteNotConfigured("no token")
        return quotes(symbols, kind)

    def finish_after_recovery(seconds):
        c.sleep(seconds)
        if c.t.hour == 9 and c.t.minute >= 32:
            c.t = datetime(2026, 10, 6, 15, 31, tzinfo=R.IST)

    out = R.run_live(quote_fn=late_login, now_fn=c.now, sleep_fn=finish_after_recovery,
                     path=setup / "l.duckdb", max_failures=1)
    assert out["status"] == "complete" and out["polls"] > 0
    assert attempts > 2
    assert out["feed_health"]["reconnects"] == 1
    assert out["feed_health"]["successful_polls"] == out["polls"]


def test_missing_session_at_close_is_not_recorded_as_complete(setup):
    c = Clock(datetime(2026, 10, 6, 15, 29, tzinfo=R.IST))

    def missing(symbols, kind):
        raise KD.KiteAuthError("session rejected")

    out = R.run_live(quote_fn=missing, now_fn=c.now, sleep_fn=c.sleep,
                     path=setup / "l.duckdb", max_failures=1)
    assert out["status"] == "session_unavailable" and out["polls"] == 0
    row = R.ledger(setup / "l.duckdb").execute("SELECT status FROM runs WHERE mode = 'live'").fetchone()
    assert row == ("session_unavailable",)


def test_bar_path_puts_the_low_first_on_an_up_bar():
    assert R.path_of_bar(10, 12, 9, 11) == (10, 9, 12, 11)
    assert R.path_of_bar(10, 12, 9, 9.5) == (10, 12, 9, 9.5)


def test_replay_runs_the_same_engine_on_minute_candles_and_labels_it(setup):
    day = date(2026, 10, 5)

    def candles(tok, start, end, interval):
        if interval == "day":
            return [{"ts": "2026-10-01T00:00:00+0530", "close": 100.0}, {"ts": "2026-10-05T00:00:00+0530", "close": 105.0}]
        bars = []
        for k in range(360):
            t = datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)
            px = price_at(t)
            bars.append({"ts": t.strftime("%Y-%m-%dT%H:%M:%S+0530"), "open": px, "high": px + 0.05, "low": px - 0.05,
                         "close": px, "volume": 1000})
        return bars
    out = R.run_replay(day, candles_fn=candles, token_fn=lambda s: 1, path=setup / "l.duckdb")
    assert out["symbols"] == 1 and out["summary"]["ORB"]["trades"] == 1
    ev = R.evidence(R.ledger(setup / "l.duckdb"))
    assert ev[0]["mode"] == "replay" and ev[0]["status"] == "COLLECTING"


def test_live_paper_and_replay_never_call_physical_broker_even_with_forged_flags(setup, monkeypatch):
    """Exercise both intraday simulation entry points under a forged live-order config."""
    import urllib.request

    from financial_brain.execution.oms.kite_broker import KiteBroker
    from financial_brain.forward_edge import modes

    calls = []
    monkeypatch.setattr(KiteBroker, "place", lambda *_args, **_kwargs: calls.append("place"))
    monkeypatch.setattr(KiteBroker, "_request",
                        lambda *_args, **_kwargs: pytest.fail("paper/replay called Kite transport"))
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *_args, **_kwargs: pytest.fail("paper/replay opened an HTTP transport"))
    monkeypatch.setattr(modes, "PHYSICAL_ORDERS_ENABLED", True)
    monkeypatch.setenv("FB_LIVE_ORDERS", "1")

    def candles(tok, start, end, interval):
        if interval == "day":
            return [{"ts": "2026-10-01T00:00:00+0530", "close": 100.0},
                    {"ts": "2026-10-05T00:00:00+0530", "close": 105.0}]
        return [{"ts": (datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)).strftime(
                    "%Y-%m-%dT%H:%M:%S+0530"), "open": price_at(datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)),
                 "high": price_at(datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)) + 0.05,
                 "low": price_at(datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)) - 0.05,
                 "close": price_at(datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)), "volume": 1000}
                for k in range(360)]

    clock = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    live = R.run_live(poll=3600, quote_fn=fake_quotes(clock), now_fn=clock.now, sleep_fn=clock.sleep,
                      candles_fn=candles, token_fn=lambda _symbol: 1,
                      path=setup / "forged-live-paper.duckdb")
    assert live["status"] == "complete"
    assert R.ledger(setup / "forged-live-paper.duckdb").execute(
        "SELECT COUNT(*) FROM trades").fetchone()[0] > 0

    replay = R.run_replay(date(2026, 10, 5), candles_fn=candles, token_fn=lambda _symbol: 1,
                          path=setup / "forged-replay.duckdb")
    assert replay["summary"]["ORB"]["trades"] > 0
    assert calls == []


def test_a_late_start_takes_the_opening_range_from_candles_not_from_the_days_high_and_low(setup):
    c = Clock(datetime(2026, 10, 6, 9, 50, tzinfo=R.IST))         # logged in late
    asked = []

    def candles(tok, start, end, interval):
        asked.append((start, end))
        return [{"ts": f"2026-10-06T09:{15 + k:02d}:00+0530", "open": 100.0, "high": 101.0, "low": 99.0,
                 "close": 100.0} for k in range(15)]

    def quotes(symbols, kind):                          # by now the day's high is 107: the wrong range
        px = 101.6 if c.t.minute < 55 else 107.1
        return {s: {"last_price": px, "last_trade_time": "2026-10-06 09:49:00",
                    "depth": {"buy": [{"price": px - 0.05, "quantity": 10_000}],
                              "sell": [{"price": px + 0.05, "quantity": 10_000}]},
                    "ohlc": {"open": 100.0, "high": 107.0, "low": 99.0, "close": 100.0}} for s in symbols}
    R.run_live(quote_fn=quotes, now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb",
               candles_fn=candles, token_fn=lambda s: 1)
    assert asked, "the exact range must be fetched for a late start"
    rows = R.ledger(setup / "l.duckdb").execute("SELECT stop FROM trades WHERE strategy = 'ORB'").fetchall()
    assert rows and rows[0][0] == 99.0                  # the stop is the true 09:15-09:29 low


def test_started_after_the_close_or_on_a_weekend_it_records_nothing(setup):
    for start in (datetime(2026, 10, 6, 19, 30, tzinfo=R.IST), datetime(2026, 10, 10, 10, 0, tzinfo=R.IST)):
        c = Clock(start)
        out = R.run_live(quote_fn=fake_quotes(c), now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb")
        assert out["status"] == "not_a_session"
    assert not (setup / "l.duckdb").exists()


def board_daily():
    import pandas as pd
    return (pd.DataFrame({"ticker": ["X"], "z": [1.5], "alpha": [0.004], "cost": [0.003], "net": [0.001],
                          "vol_60": [0.25], "adv20": [5e9]}), date(2026, 10, 5), None)


def test_the_live_day_posts_a_0930_board_and_resolves_it_at_the_close(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    permission = {"source_id": "KITE_CONNECT_READ_ONLY", "use": "PAPER_SIMULATION",
                  "status": "USE_ALLOWED", "effective_from": "2026-01-01",
                  "effective_through": None, "evidence_ref": "tests/synthetic-feed",
                  "reviewer": "test-fixture"}
    R.run_live(quote_fn=fake_quotes(c), now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb",
               daily_fn=board_daily, data_permission=permission)
    con = R.ledger(setup / "l.duckdb")
    row = con.execute("SELECT symbol, top, clears, ret_close FROM board WHERE mode = 'live'").fetchone()
    assert row[0] == "X" and row[1] is True and row[2] is False and row[3] is not None
    text = (setup / "reports" / "2026-10-06-board-live.md").read_text(encoding="utf-8")
    assert "Nothing clears costs today" in text
    assert "top five beat" in (setup / "reports" / "2026-10-06-live.md").read_text(encoding="utf-8")


def test_the_replay_posts_a_board_from_the_candles(setup):
    def candles(tok, start, end, interval):
        if interval == "day":
            return [{"ts": "2026-10-01T00:00:00+0530", "close": 100.0}]
        return [{"ts": (datetime(2026, 10, 5, 9, 15) + timedelta(minutes=k)).strftime("%Y-%m-%dT%H:%M:%S+0530"),
                 "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 10} for k in range(360)]
    R.run_replay(date(2026, 10, 5), candles_fn=candles, token_fn=lambda s: 1, path=setup / "l.duckdb",
                 daily_fn=board_daily)
    con = R.ledger(setup / "l.duckdb")
    assert con.execute("SELECT COUNT(*) FROM board WHERE mode = 'replay' AND ret_close IS NOT NULL").fetchone()[0] == 1


def test_live_fills_use_the_order_book_from_full_quotes(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    base = fake_quotes(c)
    kinds = []

    def q(symbols, kind):
        kinds.append(kind)
        out = base(symbols, kind)
        for v in out.values():
            v["timestamp"] = c.now().isoformat()
            v["depth"] = {"buy": [{"price": v["last_price"] - 0.05, "quantity": 10}],
                          "sell": [{"price": v["last_price"] + 0.05, "quantity": 12}]}
        return out
    out = R.run_live(poll=900, quote_fn=q, now_fn=c.now, sleep_fn=c.sleep, path=setup / "l.duckdb")
    assert set(kinds) == {"full"}
    assert out["forward_quote_archive"]["archived"] > 0
    from financial_brain.forward_edge.quote_archive import QuoteArchive
    archive = QuoteArchive(setup / "l-forward-events.sqlite")
    event = archive.get(archive._con.execute("SELECT event_id FROM market_events LIMIT 1").fetchone()[0])
    archive.close()
    assert event.source == "KITE_CONNECT_READ_ONLY" and event.venue == "NSE"
    assert event.received_at == event.available_at
    assert event.event_time <= event.received_at
    row = R.ledger(setup / "l.duckdb").execute(
        "SELECT entry_px, entry_decision_px, spread_bp, shortfall_bp FROM trades").fetchone()
    assert row[0] == pytest.approx(row[1] + 0.05) and row[2] > 0 and row[3] > 0


def _feed_breaks_after_entry(c, recover_at=None):
    good = fake_quotes(c)

    def q(symbols, kind):
        m = c.t.hour * 60 + c.t.minute
        if m >= 592 and (recover_at is None or m < recover_at):      # 09:52: after the ORB entry
            raise OSError("getaddrinfo failed")
        if m < 592:
            return good(symbols, kind)
        recovered_px = 107.1 if recover_at is not None else 100.2
        return {s: {"last_price": recovered_px, "last_trade_time": "2026-10-06 11:00:00",
                    "depth": {"buy": [{"price": recovered_px - 0.05, "quantity": 10_000}],
                              "sell": [{"price": recovered_px + 0.05, "quantity": 10_000}]},
                    "ohlc": {"open": 100.0, "high": max(101.0, recovered_px), "low": 99.0,
                             "close": 100.0}} for s in symbols}
    return q


def test_feed_failure_at_flatten_keeps_positions_open_and_last_quote_valuation_only(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    out = R.run_live(quote_fn=_feed_breaks_after_entry(c), now_fn=c.now, sleep_fn=c.sleep,
                     path=setup / "l.duckdb", max_failures=5)
    assert out["status"] == "aborted"
    assert out["unresolved_positions"] > 0
    assert out["valuation_estimate_only"] is True
    assert out["realized_pnl_released"] is False
    con = R.ledger(setup / "l.duckdb")
    rows = con.execute("SELECT exit_reason, exit_px, exit_ts, gross_pnl, net_pnl FROM trades").fetchall()
    open_rows = [row for row in rows if row[2] is None]
    assert open_rows and all(row[0:2] == (None, None) for row in open_rows)
    assert all(row[3:] == (0.0, 0.0) for row in open_rows)
    run_note = con.execute("SELECT status, note FROM runs WHERE mode = 'live'").fetchone()
    assert run_note[0] == "aborted"
    assert '"valuation_estimate_only":true' in run_note[1]
    assert '"unresolved_positions":' in run_note[1]


def test_feed_failure_that_recovers_keeps_the_rules_running(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    out = R.run_live(quote_fn=_feed_breaks_after_entry(c, recover_at=660), now_fn=c.now, sleep_fn=c.sleep,
                     path=setup / "l.duckdb", max_failures=5)
    assert out["status"] == "complete"
    rows = R.ledger(setup / "l.duckdb").execute("SELECT exit_reason FROM trades").fetchall()
    assert ("target",) in rows


def test_feed_outage_recovery_does_not_synthesize_exit_for_open_position(setup):
    c = Clock(datetime(2026, 10, 6, 9, 10, tzinfo=R.IST))
    good = fake_quotes(c)

    def quote(symbols, kind):
        minute = c.t.hour * 60 + c.t.minute
        if 592 <= minute < 600 or minute >= 915:  # outage after entry, recovery, outage at flatten
            raise OSError("simulated quote-feed outage")
        if minute < 592:
            return good(symbols, kind)
        return {symbol: {"last_price": 100.2, "last_trade_time": "2026-10-06 10:01:00",
                         "depth": {"buy": [{"price": 100.15, "quantity": 10_000}],
                                   "sell": [{"price": 100.25, "quantity": 10_000}]},
                         "ohlc": {"open": 100.0, "high": 100.2, "low": 100.2, "close": 100.2}}
                for symbol in symbols}

    out = R.run_live(poll=300, quote_fn=quote, now_fn=c.now, sleep_fn=c.sleep,
                     path=setup / "outage-recovery-open.duckdb", max_failures=5)
    assert out["status"] == "aborted"
    assert out["unresolved_positions"] > 0
    assert out["valuation_estimate_only"] is True
    assert out["realized_pnl_released"] is False
    con = R.ledger(setup / "outage-recovery-open.duckdb")
    rows = con.execute("SELECT exit_reason, exit_px, exit_ts, gross_pnl, net_pnl FROM trades").fetchall()
    open_rows = [row for row in rows if row[2] is None]
    assert open_rows and all(row[0:2] == (None, None) for row in open_rows)
    assert all(row[3:] == (0.0, 0.0) for row in open_rows)
