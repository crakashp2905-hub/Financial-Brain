"""F05 - conservative paper execution (FE-0055 .. FE-0068). Offline. Cost rates below are FIXTURE values, not real rates."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from financial_brain.forward_edge import execution as X

T0 = datetime(2027, 1, 4, 3, 46, tzinfo=timezone.utc)
LAT = timedelta(milliseconds=200)


def _q(offset_ms: int, bid: str, ask: str, bq: int = 100, aq: int = 100) -> X.Quote:
    return X.Quote(T0 + timedelta(milliseconds=offset_ms), D(bid), D(ask), bq, aq)


def _intent(side="BUY", qty=50, limit=None, tick="0.05") -> X.OrderIntent:
    return X.OrderIntent("INFY", side, qty, T0, D(tick), D(limit) if limit else None)


# ---- FE-0055 canonical intent ----

def test_same_signal_from_two_engines_gives_the_same_intent() -> None:
    sig = {"instrument": "INFY", "side": "BUY", "quantity": 10, "decision_utc": T0, "limit": "1500.10"}
    a = X.intent_from_signal({**sig, "engine": "paper_engine"}, tick=D("0.05"))
    b = X.intent_from_signal({**sig, "engine": "kernel"}, tick=D("0.05"))
    assert a == b and a.limit == D("1500.10")


# ---- FE-0056 no hindsight ----

def test_fill_never_uses_a_quote_before_decision_plus_latency() -> None:
    quotes = [_q(-1000, "1400.00", "1400.05"), _q(100, "1450.00", "1450.05"), _q(300, "1500.00", "1500.05")]
    r = X.marketable_limit(_intent(), quotes, LAT)
    assert r.status == "FILLED" and r.avg_price == D("1500.05")   # the 300 ms quote, not the cheaper earlier ones
    assert r.simulation_fidelity == "OBSERVED_QUOTE_SIM"
    assert r.quote_provenance_hash and r.quote_available_utc == T0 + timedelta(milliseconds=300)
    assert r.as_dict()["simulation_fidelity"] == "OBSERVED_QUOTE_SIM"


def test_quote_provenance_hash_changes_when_source_or_exchange_changes() -> None:
    base = X.Quote(T0 + timedelta(milliseconds=300), D("100"), D("101"), 10, 10,
                   source="kite", exchange="NSE")
    changed = X.Quote(T0 + timedelta(milliseconds=300), D("100"), D("101"), 10, 10,
                      source="archive", exchange="NSE")
    first = X.marketable_limit(_intent(), [base], LAT)
    second = X.marketable_limit(_intent(), [changed], LAT)
    assert first.quote_provenance_hash != second.quote_provenance_hash
    assert first.as_dict()["quote_source"] == "kite"
    assert first.as_dict()["quote_exchange"] == "NSE"


def test_no_quote_after_latency_is_a_recorded_miss() -> None:
    r = X.marketable_limit(_intent(), [_q(-5, "1400.00", "1400.05")], LAT)
    assert (r.status, r.reason, r.filled_qty) == ("MISSED", "NO_QUOTE_AFTER_LATENCY", 0)


@pytest.mark.parametrize("quote,side", [
    (X.Quote(T0 + timedelta(milliseconds=300), None, D("100.05"), 10, 10), "BUY"),
    (X.Quote(T0 + timedelta(milliseconds=300), D("100.00"), None, 10, 10), "SELL"),
    (_q(300, "100.00", "100.05", bq=0, aq=10), "BUY"),
    (_q(300, "100.00", "100.05", bq=10, aq=0), "SELL"),
    (_q(300, "100.05", "100.00"), "BUY"),
])
def test_incomplete_or_non_executable_two_sided_quotes_fail_closed(quote, side) -> None:
    result = X.marketable_limit(_intent(side), [quote], LAT)
    assert result.status == "MISSED"
    assert result.filled_qty == 0
    assert result.reason == "INVALID_OR_MISSING_TWO_SIDED_QUOTE"


# ---- FE-0057 marketable limit ----

def test_buy_pays_the_ask_and_sell_receives_the_bid_never_the_mid() -> None:
    qs = [_q(300, "1500.00", "1500.10")]
    assert X.marketable_limit(_intent("BUY"), qs, LAT).avg_price == D("1500.10")
    assert X.marketable_limit(_intent("SELL"), qs, LAT).avg_price == D("1500.00")


def test_tick_rounding_goes_against_the_trader() -> None:
    qs = [_q(300, "1500.02", "1500.03")]
    assert X.marketable_limit(_intent("BUY"), qs, LAT).avg_price == D("1500.05")
    assert X.marketable_limit(_intent("SELL"), qs, LAT).avg_price == D("1500.00")


def test_visible_size_caps_the_fill_and_limit_protects_the_buyer() -> None:
    qs = [_q(300, "1500.00", "1500.05", aq=20)]
    r = X.marketable_limit(_intent(qty=50), qs, LAT)
    assert (r.status, r.filled_qty, r.reason) == ("PARTIAL", 20, "VISIBLE_SIZE_CAP")
    assert X.marketable_limit(_intent(limit="1500.00"), qs, LAT).reason == "LIMIT_NOT_MARKETABLE"


# ---- FE-0058 passive limit ----

def test_touching_the_limit_is_not_a_fill_and_queue_is_disclosed_unknown() -> None:
    trades = [(T0 + timedelta(seconds=1), D("1500.00"), 500)]
    r = X.passive_limit(_intent(limit="1500.00"), trades, LAT)
    assert r.status == "MISSED" and r.queue_position_known is False


def test_trade_through_fills_at_the_limit_not_the_better_print() -> None:
    trades = [(T0 + timedelta(seconds=1), D("1499.50"), 30), (T0 + timedelta(seconds=2), D("1499.40"), 100)]
    r = X.passive_limit(_intent(limit="1500.00", qty=50), trades, LAT)
    assert (r.status, r.filled_qty, r.avg_price) == ("FILLED", 50, D("1500.0000"))
    assert r.queue_position_known is False


# ---- FE-0059 adverse selection, bands, slices ----

def test_adverse_selection_moves_price_against_the_trader() -> None:
    base = X.ExecResult("FILLED", 10, D("1000"), "x")
    assert X.apply_adverse_selection(base, "BUY", D("10")).avg_price == D("1001.000")
    assert X.apply_adverse_selection(base, "SELL", D("10")).avg_price == D("999.000")


def test_price_band_rejects_and_freeze_quantity_slices() -> None:
    qs = [_q(300, "1500.00", "1500.05")]
    r = X.marketable_limit(_intent(), qs, LAT, price_band=(D("1000"), D("1400")))
    assert (r.status, r.reason) == ("REJECTED", "PRICE_BAND")
    assert X.slice_for_freeze(2500, 1000) == [1000, 1000, 500]
    with pytest.raises(X.ExecutionError):
        X.slice_for_freeze(10, 0)


# ---- FE-0060 effective-dated costs ----

def _sched() -> X.CostSchedule:
    old = X.CostRule(date(2026, 1, 1), D("3"), D("0.3"), D("1"), D("1"), D("0.1"), D("0.18"))
    new = X.CostRule(date(2026, 4, 1), D("3"), D("0.3"), D("1"), D("1.25"), D("0.1"), D("0.18"))
    return X.CostSchedule({"FIXTURE_EQ": (old, new)})


def test_cost_rule_is_selected_by_effective_date_and_side() -> None:
    s = _sched()
    sell_old = s.charges("FIXTURE_EQ", "SELL", D("100000"), date(2026, 3, 31))
    sell_new = s.charges("FIXTURE_EQ", "SELL", D("100000"), date(2026, 4, 1))
    assert sell_old["stt"] == D("10.00") and sell_new["stt"] == D("12.50")
    buy = s.charges("FIXTURE_EQ", "BUY", D("100000"), date(2026, 4, 1))
    assert buy["stamp"] == D("1.00") and sell_new["stamp"] == D("0.00")
    with pytest.raises(X.ExecutionError, match="no cost rule"):
        s.charges("FIXTURE_EQ", "BUY", D("1"), date(2025, 12, 31))


def test_total_is_rounded_once_from_unrounded_parts() -> None:
    s = X.CostSchedule({"S": (X.CostRule(date(2026, 1, 1), D("1"), D("1"), D("0"), D("0"), D("0"), D("0")),)})
    c = s.charges("S", "BUY", D("333.33"), date(2026, 1, 2))
    assert c["total"] == D("0.07")          # 0.0333+0.0333 rounded once
    assert c["brokerage"] + c["exchange"] == D("0.06")  # rounding each part first would give a different total


# ---- FE-0061 stress ----

def test_stress_reports_which_scenarios_stay_positive() -> None:
    stressed = X.stress_net(D("100"), D("20"), D("10"))
    assert stressed == {D(1): D("70"), D("1.5"): D("55"), D(2): D("40")}
    assert X.positive_scenarios(X.stress_net(D("40"), D("20"), D("10"))) == [D(1)]


# ---- FE-0062 options, FE-0064 FX ----

def test_a_structure_with_one_unexecutable_leg_is_not_executable() -> None:
    good = (D("10"), D("11"), 50, 50)
    assert X.multi_leg_executable([good, good]) == (True, "EXECUTABLE")
    assert X.multi_leg_executable([good, (None, D("9"), 50, 50)]) == (False, "LEG_1_ONE_SIDED")
    assert X.multi_leg_executable([good, (D("9"), D("10"), 0, 50)]) == (False, "LEG_1_NO_DEPTH")


def test_margin_comes_from_the_exchange_or_the_trade_is_blocked() -> None:
    assert X.margin_or_blocked(None) == ("BLOCKED_NO_OFFICIAL_MARGIN", None)
    assert X.margin_or_blocked(D("5000")) == ("OK", D("5000"))


def test_fx_execution_is_never_allowed() -> None:
    assert X.fx_execution_allowed() is False


# ---- FE-0065 fidelity ----

def test_fidelities_are_reported_separately_and_never_summed_together() -> None:
    rs = [X.ExecutionReceipt("o1", "SIMULATED_QUOTE", 10, D("100")), X.ExecutionReceipt("o2", "OBSERVED_BROKER", 5, D("100"))]
    assert X.totals_by_fidelity(rs) == {"SIMULATED_QUOTE": D("1000"), "OBSERVED_BROKER": D("500")}
    assert X.totals_by_simulation_fidelity(rs) == {"OBSERVED_QUOTE_SIM": D("1000"), "OBSERVED_BROKER": D("500")}
    assert rs[0].as_dict()["simulation_fidelity"] == "OBSERVED_QUOTE_SIM"
    with pytest.raises(X.MixedFidelity):
        X.combined_total(rs)
    assert X.combined_total(rs[:1]) == D("1000")
    with pytest.raises(X.ExecutionError):
        X.ExecutionReceipt("o3", "GUESSED", 1, D("1"))


# ---- FE-0066 uncertainty, FE-0067 identity, FE-0068 no-trade ----

def test_fill_bounds_bracket_the_expected_price() -> None:
    qs = [_q(300, "99", "101"), _q(400, "98", "103")]
    assert X.fill_bounds("BUY", qs) == (D("101"), D("102"), D("103"))
    assert X.fill_bounds("SELL", qs) == (D("99"), D("98.5"), D("98"))


def test_post_trade_identity_catches_a_cash_or_position_error() -> None:
    kw = dict(cash_before=D("10000"), position_before=0, side="BUY", quantity=10, price=D("100"), charges=D("1.50"))
    assert X.identity_holds(cash_after=D("8998.50"), position_after=10, **kw)
    assert not X.identity_holds(cash_after=D("9000.00"), position_after=10, **kw)
    assert not X.identity_holds(cash_after=D("8998.50"), position_after=9, **kw)


def test_outage_is_a_no_trade_not_a_favourable_fill() -> None:
    qs = [_q(300, "1500.00", "1500.05")]
    r = X.execute_or_no_trade(False, ["STALE_QUOTE", "QUOTE_GAP"], _intent(), qs, LAT)
    assert (r.status, r.filled_qty, r.reason) == ("NO_TRADE", 0, "QUOTE_GAP+STALE_QUOTE")
    assert X.execute_or_no_trade(True, [], _intent(), qs, LAT).status == "FILLED"
