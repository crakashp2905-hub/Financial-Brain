"""The OMS (ADR-0005): every path against PaperBroker and a fake Kite transport - nothing touches a network."""
import io
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from financial_brain.execution.oms import broker as B
from financial_brain.execution.oms import engine as EN
from financial_brain.execution.oms import journal as J
from financial_brain.execution.oms import killswitch as KS
from financial_brain.execution.oms import kite_broker as KB
from financial_brain.execution.oms import model as M
from financial_brain.execution.oms import reconcile as RC
from financial_brain.execution.oms import risk_gate as RG
from financial_brain.execution.oms import rollout as RO
from financial_brain.execution.oms import slicer as SL
from financial_brain.execution import order_policy as OP
from financial_brain.execution.order_policy import PhysicalOrderDenied
from financial_brain.forward_edge.modes import Mode, ModeError, resolve_mode

IST = timezone(timedelta(hours=5, minutes=30))
IN_SESSION = datetime(2026, 10, 13, 10, 0, tzinfo=IST)          # a Tuesday
K = ("NSE", "ABC")


@pytest.fixture
def env(tmp_path):
    j = J.Journal(tmp_path / "oms.duckdb")
    b = B.PaperBroker()
    b.tick({K: 100.0}, observed_at=IN_SESSION)
    oms = EN.OMS(j, b, verdicts={"s": "CANDIDATE"}, stage_path=tmp_path / "stage.json", ks_path=tmp_path / "ks.json",
                 banned=frozenset(), clock=lambda: IN_SESSION,
                 account_daily_pnl_provider=lambda day: 0.0)
    yield oms, j, b, tmp_path
    j.close()


def _submit(oms, qty=10, px=100.0, side=M.BUY, symbol="ABC"):
    return oms.submit(strategy="s", day="2026-10-13", symbol=symbol, side=side, qty=qty, limit_price=px)


# ------------------------------------------------------------------ the state machine

def test_illegal_transitions_and_falling_fills_are_refused():
    o = M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.0)
    with pytest.raises(M.OrderError):
        M.advance(o, M.FILLED)                                     # NEW cannot jump to FILLED
    o = M.advance(M.advance(M.advance(o, M.APPROVED), M.SUBMITTED, broker_id="1"), M.PARTIAL, filled_qty=4)
    with pytest.raises(M.OrderError):
        M.advance(o, M.PARTIAL, filled_qty=3)
    done = M.advance(o, M.FILLED, filled_qty=10)
    with pytest.raises(M.OrderError):
        M.advance(done, M.CANCELLED)                               # terminal
    with pytest.raises(M.OrderError):
        M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 0.0)       # limit orders only


@pytest.mark.parametrize("kwargs", [
    {"qty": True},
    {"filled_qty": True},
    {"limit_price": float("inf")},
    {"limit_price": float("nan")},
    {"limit_price": 10**1000},
    {"avg_price": float("inf")},
    {"state": M.PARTIAL, "filled_qty": 0},
    {"state": M.FILLED, "filled_qty": 9},
])
def test_order_rejects_malformed_quantity_price_and_fill_state(kwargs):
    values = {"client_id": "c", "strategy": "s", "day": "d", "symbol": "ABC",
              "exchange": "NSE", "side": M.BUY, "qty": 10, "limit_price": 100.0}
    values.update(kwargs)
    with pytest.raises(M.OrderError):
        M.Order(**values)


def test_transition_rejects_fill_outside_quantity_and_mutated_order_terms():
    order = M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.0)
    open_order = M.advance(M.advance(order, M.APPROVED), M.SUBMITTED, broker_id="b-1")

    for quantity in (-1, 11, True, 1.5):
        with pytest.raises(M.OrderError):
            M.advance(open_order, M.OPEN, filled_qty=quantity)
    with pytest.raises(M.OrderError, match="order terms cannot change"):
        M.advance(open_order, M.OPEN, limit_price=1.0)
    with pytest.raises(M.OrderError, match="average fill price"):
        M.advance(open_order, M.PARTIAL, filled_qty=2, avg_price=float("nan"))


def test_filled_transition_defaults_to_full_quantity():
    order = M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.0)
    submitted = M.advance(M.advance(order, M.APPROVED), M.SUBMITTED, broker_id="b-1")
    filled = M.advance(submitted, M.FILLED)
    assert filled.filled_qty == 10


def test_the_same_intent_is_the_same_order(env):
    oms, j, b, _ = env
    a = _submit(oms)
    again = _submit(oms)
    assert a.client_id == again.client_id and len(b.orders()) == 1


# ------------------------------------------------------------------ journal

def test_journal_is_exactly_once_and_tamper_evident(env):
    oms, j, b, _ = env
    o = _submit(oms)
    n = len(j.events())
    assert j.record(j.get(o.client_id), "SUBMITTED") is False      # same event again: nothing written
    assert len(j.events()) == n and j.verify()["ok"]
    j.con.execute("UPDATE oms_events SET payload = '{}' WHERE seq = 2")
    assert j.verify() == {"ok": False, "broken_at": 2, "why": "hash"}


# ------------------------------------------------------------------ fills

def test_full_fill_and_position(env):
    oms, j, b, _ = env
    o = _submit(oms)
    oms.poll()
    assert j.get(o.client_id).state == M.FILLED and j.positions() == {K: 10}


def test_partial_fills_then_cancel_keeps_what_filled(env):
    oms, j, b, _ = env
    b.max_fill = 3
    o = _submit(oms)
    oms.poll()
    assert j.get(o.client_id).state == M.PARTIAL and j.get(o.client_id).filled_qty == 3
    b.tick({K: 100.0}, observed_at=IN_SESSION)
    oms.poll()
    assert j.get(o.client_id).filled_qty == 6
    b.cancel(j.get(o.client_id).broker_id)
    oms.poll()
    got = j.get(o.client_id)
    assert got.state == M.CANCELLED and got.filled_qty == 6 and j.positions() == {K: 6}


def test_broker_reject_path(env):
    oms, j, b, _ = env
    b.reject_symbols.add("ABC")
    o = _submit(oms)
    oms.poll()
    assert j.get(o.client_id).state == M.REJECTED and j.positions() == {}


def test_timeout_becomes_unknown_then_found_by_tag(env):
    oms, j, b, _ = env
    b.timeout_next = 1
    o = _submit(oms)
    assert j.get(o.client_id).state == M.UNKNOWN
    retry = _submit(oms)                                             # exact retry is the same durable intent
    assert retry.client_id == o.client_id and retry.state == M.UNKNOWN
    assert len(b.orders()) == 1                                     # no second broker placement
    oms.poll()
    assert j.get(o.client_id).state == M.FILLED                    # found by its tag, never re-sent
    assert len(b.orders()) == 1


def test_unknown_order_absent_from_the_book_is_not_found_after_grace(env):
    oms, j, b, _ = env
    b.timeout_next = 1
    o = _submit(oms)
    b._orders.clear()                                              # the request never reached the broker
    for _ in range(EN.UNKNOWN_GRACE):
        oms.poll()
    assert j.get(o.client_id).state == M.NOT_FOUND
    retry = _submit(oms)
    assert retry.client_id == o.client_id and retry.state == M.NOT_FOUND
    assert not b.orders()                                            # terminal unknown is not resent implicitly


def test_rollback_cancels_paper_orders_latches_kill_switch_and_returns_journal_hash(env):
    oms, journal, broker, tmp = env
    order = M.Order("rollback-paper-1", "s", "2026-10-13", "ABC", "NSE", M.BUY, 10, 99.0)
    journal.record(order, "CREATED")
    approved = M.advance(order, M.APPROVED)
    journal.record(approved, "AUTO_APPROVED")
    broker_id = broker.place(order)
    submitted = M.advance(approved, M.SUBMITTED, broker_id=broker_id)
    journal.record(submitted, "SUBMITTED")

    result = oms.cancel_paper_orders((order.client_id,))
    assert KS.load(tmp / "ks.json")["tripped"]
    assert journal.get(order.client_id).state == M.CANCELLED
    state, digest = result[order.client_id]
    assert state == M.CANCELLED and len(digest) == 64
    assert not broker.orders() or all(item.state == M.CANCELLED for item in broker.orders())


def test_rollback_cancel_dispatch_refuses_nonpaper_broker(env):
    oms, journal, broker, _ = env
    broker.name = "kite"
    with pytest.raises(PermissionError, match="paper broker"):
        oms.cancel_paper_orders(("any-order",))


# ------------------------------------------------------------------ gate

def test_risk_gate_refusals(env):
    oms, j, b, tmp = env
    lim = RO.SMALL
    o = M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.0)
    ok = RG.Context(now=IN_SESSION, ltp=100.0, quote_exchange_at=IN_SESSION,
                    quote_received_at=IN_SESSION, quote_source="PAPER_SIMULATION", account_daily_pnl_inr=0.0)
    assert RG.check(o, lim, ok) == []
    assert RG.check(o, lim, RG.Context(now=IN_SESSION.replace(hour=16), ltp=100.0))
    assert RG.check(o, lim, RG.Context(now=IN_SESSION, ltp=95.0))                 # 5% from the last price
    assert RG.check(o, lim, RG.Context(now=IN_SESSION, ltp=None))
    assert RG.check(M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 200, 100.0), lim, ok)   # 20,000 > 10,000
    assert RG.check(o, lim, RG.Context(now=IN_SESSION, ltp=100.0, banned=frozenset({"ABC"})))
    assert RG.check(o, lim, RG.Context(now=IN_SESSION, ltp=100.0, live_same_side=True))
    assert RG.check(M.Order("c", "s", "d", "ABC", "NSE", M.SELL, 10, 100.0), lim, ok)   # short sale in delivery
    assert RG.check(M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.03), lim, ok)   # off the tick grid
    r = _submit(oms, px=103.0)
    assert j.get(r.client_id).state == M.REJECTED_RISK and "from the last price" in r.reason


def test_stale_quote_unknown_pnl_account_loss_and_failed_execution_brakes(env):
    oms, _, _, _ = env
    lim = RO.SMALL
    order = M.Order("c", "s", "d", "ABC", "NSE", M.BUY, 10, 100.0)
    base = RG.Context(now=IN_SESSION, ltp=100.0, quote_exchange_at=IN_SESSION,
                      quote_received_at=IN_SESSION, quote_source="PAPER_SIMULATION", account_daily_pnl_inr=0.0)
    stale = RG.check(order, lim, RG.Context(**{**base.__dict__,
        "quote_exchange_at": IN_SESSION - timedelta(seconds=6)}))
    assert any("exchange is stale" in reason for reason in stale)
    missing_pnl = RG.check(order, lim, RG.Context(**{**base.__dict__, "account_daily_pnl_inr": None}))
    assert any("account daily P&L is missing" in reason for reason in missing_pnl)
    loss = RG.check(order, lim, RG.Context(**{**base.__dict__,
        "account_daily_pnl_inr": -lim.max_daily_account_loss_inr}))
    assert any("account daily loss" in reason for reason in loss)
    failures = RG.check(order, lim, RG.Context(**{**base.__dict__,
        "failed_executions_today": lim.max_failed_executions_per_day}))
    assert any("failed executions today" in reason for reason in failures)

    oms.paper_limits = RG.Limits(**{**lim.__dict__, "max_failed_executions_per_day": 1})
    _, _, broker, _ = env
    broker.reject_symbols.add("BAD")
    broker.tick({("NSE", "BAD"): 100.0}, observed_at=IN_SESSION)
    failed = _submit(oms, symbol="BAD")
    oms.poll()
    assert oms.j.get(failed.client_id).state == M.REJECTED
    broker.tick({("NSE", "NEXT"): 100.0}, observed_at=IN_SESSION)
    stopped = _submit(oms, symbol="NEXT")
    assert stopped.state == M.REJECTED_RISK and "failed executions today" in stopped.reason


def test_missing_accounting_provider_and_invalid_quote_values_fail_closed(env):
    oms, _, broker, _ = env
    oms.account_daily_pnl_provider = None
    missing = _submit(oms, symbol="NO-PNL")
    assert missing.state == M.REJECTED_RISK and "account daily P&L is missing" in missing.reason

    broker.tick({("NSE", "NAN"): float("nan")}, observed_at=IN_SESSION)
    invalid = _submit(oms, symbol="NAN")
    assert invalid.state == M.REJECTED_RISK and "no last price" in invalid.reason


def test_unreadable_ban_list_refuses_everything(env):
    oms, j, b, _ = env
    oms.banned = None
    assert _submit(oms).state == M.REJECTED_RISK


def test_ban_list_parser():
    text = "Securities in Ban For Trade Date 13-OCT-2026:\n1,ABC\n2,M&M\nfooter,x y\n"
    assert RG.parse_ban_list(text) == frozenset({"ABC", "M&M"})


def test_kite_quote_snapshot_preserves_exchange_timestamp(monkeypatch):
    from financial_brain.providers import kite_data

    monkeypatch.setattr(kite_data, "quote", lambda symbols, kind: {
        "NSE:ABC": {"last_price": 100.0, "timestamp": "2026-10-13 10:00:00"}
    })
    broker = KB.KiteBroker("CANDIDATE")
    quote = broker.quote_snapshot([K])[K]
    assert quote.exchange_at == IN_SESSION.astimezone(timezone.utc)
    assert quote.received_at is not None and quote.source == "KITE_CONNECT_READ_ONLY"


# ------------------------------------------------------------------ stages, approvals, kill switch

def test_ticket_stage_needs_a_human(env, tmp_path):
    oms, j, b, tmp = env
    RO._write({"stage": RO.TICKET, "since": "2026-10-13", "history": []}, tmp / "stage.json")
    o = _submit(oms)
    assert o.state == M.AWAITING_APPROVAL and b.orders() == []
    with pytest.raises(PermissionError):
        oms.approve(o.client_id, "agent:claude")
    oms.approve(o.client_id, "Akash")
    oms.poll()
    assert j.get(o.client_id).state == M.FILLED


def test_ticket_approval_rechecks_market_freshness_and_account_loss(env, tmp_path):
    oms, j, broker, _ = env
    RO._write({"stage": RO.TICKET, "since": "2026-10-13", "history": []}, tmp_path / "stage.json")
    oms.stage_path = tmp_path / "stage.json"
    o = _submit(oms)
    broker.tick({K: 100.0}, observed_at=IN_SESSION - timedelta(seconds=6))
    blocked = oms.approve(o.client_id, "Akash")
    assert blocked.state == M.CANCELLED and "exchange is stale" in blocked.reason

    broker.tick({K: 100.0}, observed_at=IN_SESSION)
    broker.tick({("NSE", "DEF"): 100.0}, observed_at=IN_SESSION)
    o2 = _submit(oms, symbol="DEF")
    oms.account_daily_pnl_provider = lambda day: -2_500
    blocked_loss = oms.approve(o2.client_id, "Akash")
    assert blocked_loss.state == M.CANCELLED and "account daily loss" in blocked_loss.reason


def test_kill_switch_cancels_at_the_broker_and_blocks(env):
    oms, j, b, tmp = env
    b.tick({K: 101.0}, observed_at=IN_SESSION)                     # a buy at 100 now rests
    o = _submit(oms, px=101.0 - 0.95)
    assert j.get(o.client_id).state == M.SUBMITTED
    KS.trip("test", b, path=tmp / "ks.json", journal=j)
    oms.poll()
    assert j.get(o.client_id).state == M.CANCELLED
    assert _submit(oms, qty=5, px=100.95).state == M.REJECTED_RISK
    with pytest.raises(KS.KillSwitchError):
        KS.reset("agent:claude", "no", path=tmp / "ks.json")
    KS.reset("Akash", "checked", path=tmp / "ks.json")


def test_reconciliation_mismatch_demotes_and_trips(env):
    oms, j, b, tmp = env
    RO._write({"stage": RO.SMALL_AUTO, "since": "2026-10-13", "history": []}, tmp / "stage.json")
    _submit(oms)
    oms.poll()
    b._pos[K] += 5                                                 # shares the journal never recorded
    res = RC.run(j, b, stage_path=tmp / "stage.json", ks_path=tmp / "ks.json")
    assert not res["ok"] and res["diffs"][0]["diff"] == 5
    assert RO.load(tmp / "stage.json")["stage"] == RO.TICKET
    assert KS.load(tmp / "ks.json")["tripped"]


def test_promotion_rules(tmp_path):
    p = tmp_path / "stage.json"
    good = {"strategy_verdict_at_least": "CANDIDATE", "paper_oms_sessions": 10, "journal_chain_ok": True,
            "runbook_read_by_owner": True}
    with pytest.raises(RO.RolloutError):
        RO.promote(RO.TICKET, "agent:claude", good, path=p)
    with pytest.raises(RO.RolloutError):
        RO.promote(RO.SMALL_AUTO, "Akash", good, path=p)            # a jump
    with pytest.raises(RO.RolloutError, match="paper_oms_sessions"):
        RO.promote(RO.TICKET, "Akash", {**good, "paper_oms_sessions": 3}, path=p)
    with pytest.raises(RO.RolloutError, match="strategy_verdict"):
        RO.promote(RO.TICKET, "Akash", {**good, "strategy_verdict_at_least": "FAIL"}, path=p)
    assert RO.promote(RO.TICKET, "Akash", good, path=p)["stage"] == RO.TICKET
    assert not RO.eligible(RO.SMALL_AUTO, "CANDIDATE") and RO.eligible(RO.SMALL_AUTO, "CONFIRMED")


# ------------------------------------------------------------------ the Kite broker's locks

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_kite_broker_is_locked_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("FB_LIVE_ORDERS", raising=False)
    sent = []
    kb = KB.KiteBroker("CONFIRMED", opener=lambda req, timeout: sent.append(req), stage_path=tmp_path / "s.json",
                       ks_path=tmp_path / "k.json")
    o = M.Order(M.client_id("s", "d", "ABC", M.BUY, 1), "s", "d", "ABC", "NSE", M.BUY, 1, 100.0)
    with pytest.raises(KB.LiveLocked) as e:
        kb.place(o)
    assert "FB_LIVE_ORDERS" in str(e.value) and "stage is OFF" in str(e.value) and sent == []


def test_shared_physical_order_lock_blocks_legacy_writes_even_when_every_legacy_lock_is_open(tmp_path, monkeypatch):
    monkeypatch.setenv("FB_LIVE_ORDERS", "1")
    monkeypatch.setenv("KITE_API_KEY", "test-key")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(OP, "PHYSICAL_ORDERS_ENABLED", True)
    RO._write({"stage": RO.SMALL_AUTO, "history": []}, tmp_path / "s.json")
    sent = []

    def opener(req, timeout):
        sent.append(req)
        return _Resp(json.dumps({"status": "success", "data": {"order_id": "should-not-exist"}}).encode())

    o = M.Order(M.client_id("s", "d", "ABC", M.BUY, 1), "s", "d", "ABC", "NSE", M.BUY, 1, 100.0)
    assert KB.locks("CANDIDATE", stage_path=tmp_path / "s.json", ks_path=tmp_path / "k.json")   # stage 2 needs CONFIRMED
    kb = KB.KiteBroker("CONFIRMED", opener=opener, stage_path=tmp_path / "s.json", ks_path=tmp_path / "k.json")
    assert not KB.locks("CONFIRMED", stage_path=tmp_path / "s.json", ks_path=tmp_path / "k.json")
    with pytest.raises(ModeError, match="permanently disabled"):
        resolve_mode(Mode.LIVE_CASH, now=datetime.now(timezone.utc))
    with pytest.raises(PhysicalOrderDenied, match="disabled by build policy"):
        kb.place(o)
    with pytest.raises(PhysicalOrderDenied, match="disabled by build policy"):
        kb.cancel("2610130001")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(PhysicalOrderDenied, match="disabled by build policy"):
            kb._request(method, "/orders/regular", {"quantity": 1})
    assert sent == []


# ------------------------------------------------------------------ slicing

def test_vwap_respects_the_participation_cap_and_reports_the_rest():
    curve = np.array([0.2, 0.1, 0.1, 0.1, 0.1, 0.4])
    s = SL.schedule(1000, kind="VWAP", intervals=6, curve=curve, expected_volume=5000, participation=0.10)
    caps = 0.10 * 5000 * curve
    assert all(c.qty <= cap + 1e-9 for c, cap in zip(s["children"], caps))
    assert sum(c.qty for c in s["children"]) + s["unfilled"] == 1000 and s["unfilled"] > 0
    t = SL.schedule(120, kind="TWAP", intervals=12)
    assert [c.qty for c in t["children"]] == [10] * 12 and t["unfilled"] == 0
    assert SL.child_limit(100.0, M.BUY) == 100.05 and SL.child_limit(100.0, M.SELL) == 99.95


def test_the_order_path_lives_in_one_file_only():
    """ADR-0005: providers/ stays read-only; the only module that can build an order request is kite_broker.py."""
    import pathlib

    import financial_brain
    root = pathlib.Path(financial_brain.__file__).parent
    allowed = root / "execution" / "oms" / "kite_broker.py"
    for path in root.rglob("*.py"):
        if path == allowed:
            continue
        body = path.read_text(encoding="utf-8")
        assert '"/orders/regular' not in body and "'/orders/regular" not in body, path
        if "api.kite.trade" in body:                      # a file that talks to Kite may only read
            assert 'method="POST"' not in body and 'method="DELETE"' not in body, path


def test_small_tier_reaches_ticket_only_under_its_own_cap(tmp_path):
    p = tmp_path / "stage.json"
    RO._write({"stage": RO.TICKET, "history": []}, p)
    assert RO.eligible(RO.TICKET, "CANDIDATE_SMALL") and not RO.eligible(RO.SMALL_AUTO, "CANDIDATE_SMALL")
    assert RO.limits(RO.load(p), "CANDIDATE_SMALL").max_gross_inr == 25_000
    RO._write({"stage": RO.SMALL_AUTO, "history": []}, p)
    assert RO.limits(RO.load(p), "CANDIDATE_SMALL") is None              # never above TICKET


def test_execution_quality_by_bucket():
    from financial_brain.execution.oms import model as M
    from financial_brain.execution.oms import quality as Q
    a = M.Order(client_id="c1", strategy="s", day="d", symbol="BIG", exchange="NSE", side=M.BUY, qty=10, limit_price=101,
                state=M.FILLED, filled_qty=10, avg_price=100.2, arrival_price=100.0)
    b = M.Order(client_id="c2", strategy="s", day="d", symbol="SMALLCO", exchange="NSE", side=M.SELL, qty=10,
                limit_price=99, state=M.CANCELLED, filled_qty=4, avg_price=99.0, arrival_price=100.0)
    c = M.Order(client_id="c3", strategy="s", day="d", symbol="SMALLCO", exchange="NSE", side=M.BUY, qty=5,
                limit_price=99, state=M.REJECTED_RISK)
    ev = [{"client_id": "c1", "state": M.SUBMITTED, "at": "2026-10-16T09:20:00"},
          {"client_id": "c1", "state": M.FILLED, "at": "2026-10-16T09:20:03"}]
    r = Q.report([a, b, c], ev, {"BIG": 6e9, "SMALLCO": 5e7})
    assert r["mega"]["slippage_bp"] == pytest.approx(20.0) and r["mega"]["latency_s_median"] == 3.0
    assert r["mega"]["gap_bp"] == pytest.approx(20.0 - 12.5)
    assert r["small"]["risk_rejected"] == 1 and r["small"]["fill_rate"] == pytest.approx(0.4)
    assert r["small"]["slippage_bp"] == pytest.approx(100.0) and r["small"]["partial_share"] == 1.0
