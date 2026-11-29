from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.forward_edge.option_surface import (
    OptionSurfaceError,
    OptionSurfaceQuote,
    OptionSurfaceRequest,
    build_option_surface,
)
from financial_brain.kernel.options import bsm_price


AS_OF = datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc)
EXPIRY = AS_OF + timedelta(days=30)
SOURCE_SHA = "a" * 64


def _quote(strike: float, *, call=True, price=None, observed_at=AS_OF, available_at=AS_OF,
           bid_qty=10, ask_qty=10, spread=0.001, expiry=EXPIRY, oi=None,
           oi_observed_at=None, oi_available_at=None):
    t = (expiry - AS_OF).total_seconds() / (365 * 24 * 60 * 60)
    mid = price if price is not None else bsm_price(100, strike, t, 0.05, 0.25, call)
    return OptionSurfaceQuote(
        f"q-{expiry.isoformat()}-{strike}-{'C' if call else 'P'}", "KITE_FIXTURE", SOURCE_SHA, "NSE:NIFTY",
        f"NFO:NIFTY-{strike}-{'CE' if call else 'PE'}", expiry, strike,
        "CE" if call else "PE", observed_at, available_at,
        mid - spread / 2, mid + spread / 2, bid_qty, ask_qty, oi, oi_observed_at, oi_available_at,
    )


def _request(quotes=None):
    return OptionSurfaceRequest("NSE:NIFTY", 100, 0.05, 0, AS_OF, 2, 100,
                                tuple(quotes or (_quote(90), _quote(100), _quote(110))))


def test_surface_snapshot_has_iv_greeks_source_hash_and_static_arbitrage_checks():
    result = build_option_surface(_request())
    assert result["quality_gate"] == "PASS"
    assert result["calendar_spread_arbitrage"] == "NOT_TESTED"
    assert result["arbitrage_checks"][0]["call_monotonicity"] == "PASS"
    assert result["arbitrage_checks"][0]["butterfly_convexity"] == "PASS"
    assert len(result["snapshot_sha256"]) == 64
    assert len(result["points"]) == 3
    assert all(0 < point["implied_volatility"] < 5 for point in result["points"])
    assert all(point["source_sha256"] == SOURCE_SHA for point in result["points"])


def test_surface_rejects_stale_future_and_wide_quotes():
    stale = _quote(90, observed_at=AS_OF - timedelta(seconds=3),
                   available_at=AS_OF - timedelta(seconds=3))
    with pytest.raises(OptionSurfaceError, match="stale"):
        build_option_surface(_request((stale, _quote(100), _quote(110))))
    future = _quote(90, available_at=AS_OF + timedelta(seconds=1))
    with pytest.raises(OptionSurfaceError, match="unavailable"):
        build_option_surface(_request((future, _quote(100), _quote(110))))
    wide = _quote(90, spread=2)
    with pytest.raises(OptionSurfaceError, match="three clean distinct strikes"):
        build_option_surface(_request((wide, _quote(100), _quote(110))))


def test_surface_excludes_wide_quote_when_clean_strikes_still_support_checks():
    request = _request((_quote(80), _quote(90, spread=10), _quote(100),
                        _quote(110), _quote(120)))
    result = build_option_surface(replace(request, max_spread_bps=2000))
    assert result["coverage_status"] == "DEGRADED"
    assert result["excluded_quotes"][0]["reason"] == "SPREAD_EXCEEDS_POLICY"
    assert len(result["points"]) == 4
    assert result["arbitrage_checks"][0]["call_monotonicity"] == "PASS"


def test_surface_rejects_duplicate_or_cross_underlying_quotes():
    quotes = (_quote(90), replace(_quote(90), quote_id="q-duplicate"), _quote(110))
    with pytest.raises(OptionSurfaceError, match="duplicate option side"):
        build_option_surface(_request(quotes))
    wrong = replace(_quote(90), underlying_id="NSE:BANKNIFTY")
    with pytest.raises(OptionSurfaceError, match="underlying"):
        build_option_surface(_request((wrong, _quote(100), _quote(110))))


def test_surface_rejects_call_price_butterfly_violation():
    quotes = (_quote(90, price=20), _quote(100, price=17), _quote(110, price=11))
    with pytest.raises(OptionSurfaceError, match="convex"):
        build_option_surface(_request(quotes))


def test_surface_accepts_put_quotes_through_parity_conversion():
    puts = tuple(_quote(strike, call=False) for strike in (90, 100, 110))
    result = build_option_surface(_request(puts))
    assert len(result["points"]) == 3
    assert result["arbitrage_checks"][0]["call_monotonicity"] == "PASS"


@pytest.mark.parametrize("changes", [
    {"bid": 0.0}, {"bid": -1.0}, {"bid": float("nan")}, {"ask": float("inf")},
    {"ask": 0.0}, {"expiry_at": AS_OF}, {"option_type": "XX"},
    {"bid_quantity": 0}, {"ask_quantity": -1},
])
def test_option_chain_mutations_fail_contract_quality_and_expiry_gates(changes):
    invalid = replace(_quote(90), **changes)
    with pytest.raises(OptionSurfaceError):
        build_option_surface(_request((invalid, _quote(100), _quote(110))))


def test_option_surface_refuses_nonfinite_greeks_from_any_pricer(monkeypatch):
    import financial_brain.forward_edge.option_surface as surface

    monkeypatch.setattr(surface, "greeks", lambda *_args: {"delta": float("nan"), "gamma": 0.0})
    with pytest.raises(OptionSurfaceError, match="Greek values must be finite"):
        build_option_surface(_request())


def test_option_surface_reports_side_specific_greeks_skew_term_structure_and_observed_oi():
    expiry2 = AS_OF + timedelta(days=60)
    quotes = []
    for expiry in (EXPIRY, expiry2):
        for strike in (90, 95, 100, 105, 110):
            for call in (True, False):
                quotes.append(_quote(strike, call=call, expiry=expiry, oi=100 + strike,
                                     oi_observed_at=AS_OF, oi_available_at=AS_OF))
    result = build_option_surface(_request(quotes))
    assert result["schema"] == "fb.option-iv-surface.v2"
    assert len(result["points"]) == 20
    assert {point["option_type"] for point in result["points"]} == {"CE", "PE"}
    assert all("delta" in point["greeks"] for point in result["points"])
    assert len(result["expiry_summaries"]) == 2
    assert len(result["term_structure"]) == 1
    first = result["expiry_summaries"][0]
    assert first["open_interest_status"] == "COMPLETE"
    assert first["call_open_interest"] == sum(100 + strike for strike in (90, 95, 100, 105, 110))
    assert first["put_call_oi_ratio"] == 1.0
    assert first["risk_reversal_25d"] is not None


def test_option_surface_marks_missing_or_partial_oi_without_inventing_values():
    quotes = [_quote(strike) for strike in (90, 100, 110)]
    missing = build_option_surface(_request(quotes))
    assert missing["expiry_summaries"][0]["open_interest_status"] == "MISSING"
    assert missing["expiry_summaries"][0]["call_open_interest"] is None
    quotes[0] = _quote(90, oi=50, oi_observed_at=AS_OF, oi_available_at=AS_OF)
    partial = build_option_surface(_request(quotes))
    assert partial["expiry_summaries"][0]["open_interest_status"] == "PARTIAL"
    assert partial["expiry_summaries"][0]["put_call_oi_ratio"] is None


def test_option_surface_rejects_oi_without_valid_asof_provenance():
    quote = _quote(90, oi=50, oi_observed_at=AS_OF + timedelta(seconds=1),
                   oi_available_at=AS_OF + timedelta(seconds=1))
    with pytest.raises(OptionSurfaceError, match="open interest"):
        build_option_surface(_request((quote, _quote(100), _quote(110))))
