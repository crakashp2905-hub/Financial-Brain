from __future__ import annotations

from datetime import date, timedelta

import duckdb
import pytest

from financial_brain.risk import stress


def _prices(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE adjusted_prices(isin VARCHAR, business_date DATE, close_adj DOUBLE, turnover DOUBLE)")


def _indexes(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE index_levels(index_name VARCHAR, business_date DATE, close_level DOUBLE)")


def test_book_returns_empty_unavailable_and_missing_constituent_paths() -> None:
    con = duckdb.connect()
    _prices(con)
    end = date(2026, 1, 3)
    assert stress.book_returns(con, {}, end=end) == {"dates": [], "returns": [], "coverage": []}
    assert stress.book_returns(con, {"A": 1.0}, end=end) == {"dates": [], "returns": [], "coverage": []}

    con.executemany("INSERT INTO adjusted_prices VALUES (?,?,?,?)", [
        ("A", end - timedelta(days=2), 100.0, 100.0),
        ("A", end - timedelta(days=1), 40.0, 80.0),  # retain a 60% crash
        ("B", end - timedelta(days=1), 100.0, 50.0),  # no prior B price: partial coverage
        ("A", end, 0.0, 60.0),  # impossible price is excluded by the source query
    ])
    result = stress.book_returns(con, {"A": 0.5, "B": 0.5}, end=end)
    assert result["returns"] == pytest.approx([-0.6])
    assert result["coverage"] == pytest.approx([0.5])
    assert result["dates"] == [end - timedelta(days=1)]
    con.close()


def test_rolling_returns_are_compounded_and_short_windows_are_empty() -> None:
    values = [-0.10, -0.10, 0.05]
    assert stress.rolling(values, 1) == values
    assert stress.rolling(values, 2) == pytest.approx([-0.19, -0.055])
    assert stress.rolling(values, 4) == []


def test_worst_windows_reports_tail_and_keeps_short_history_explicit() -> None:
    returns = [((i % 7) - 3) / 100 for i in range(25)]
    series = {"returns": returns, "dates": [date(2026, 1, 1) + timedelta(days=i) for i in range(25)],
              "coverage": [1.0 if i % 2 else 0.5 for i in range(25)]}
    result = stress.worst_windows(series, windows=(1, 5, 21, 63), top=2)
    assert result[1]["n"] == 25
    assert result[1]["tail_n"] == 1
    assert len(result[1]["worst"]) == 2
    assert result[1]["minimum_constituent_coverage"] == 0.5
    assert result[5]["n"] == 21
    assert result[21]["n"] == 5
    assert result[63]["note"] == "too little history for this window"


def test_conditional_liquidity_reports_no_names_short_history_and_measured_ratio() -> None:
    con = duckdb.connect()
    _indexes(con)
    _prices(con)
    end = date(2026, 1, 1)
    assert stress.conditional_liquidity(con, [], end=end) == {}
    con.executemany("INSERT INTO index_levels VALUES (?,?,?)", [
        ("Nifty 500", end + timedelta(days=i), 100.0 + i) for i in range(50)
    ])
    short = stress.conditional_liquidity(con, ["A"], end=end + timedelta(days=60))
    assert "only 49 index sessions" in short["note"]

    con.execute("DELETE FROM index_levels")
    rows = []
    for i in range(101):
        day = end + timedelta(days=i)
        # Five bottom-tail days, followed by ordinary index rises.
        level = 100.0 - i if i < 6 else 94.0 + (i - 6)
        rows.append(("Nifty 500", day, level))
    con.executemany("INSERT INTO index_levels VALUES (?,?,?)", rows)
    con.executemany("INSERT INTO adjusted_prices VALUES (?,?,?,?)", [
        ("A", day, 100.0, 50.0 if i <= 6 else 100.0) for i, (_, day, _) in enumerate(rows)
    ])
    result = stress.conditional_liquidity(con, ["A"], end=end + timedelta(days=100))
    assert result["names"] == 1
    assert result["per_name"]["A"] == pytest.approx(0.5052631578947369)
    assert "spread half" in result["caveat"]
    con.close()


def test_conditional_liquidity_keeps_no_eligible_name_visible() -> None:
    con = duckdb.connect()
    _indexes(con)
    _prices(con)
    start = date(2026, 1, 1)
    levels = [("Nifty 500", start + timedelta(days=i), 100.0 + i) for i in range(101)]
    con.executemany("INSERT INTO index_levels VALUES (?,?,?)", levels)
    # Only one non-zero turnover row: below both crisis and normal sample minima.
    con.execute("INSERT INTO adjusted_prices VALUES ('A', ?, 100, 20)", [start + timedelta(days=100)])
    result = stress.conditional_liquidity(con, ["A"], end=start + timedelta(days=100))
    assert "no name had enough" in result["note"]
    assert result["crisis_sessions"] >= 5
    con.close()


def test_conditional_volatility_reports_short_history_and_vix_regimes(monkeypatch) -> None:
    con = duckdb.connect()
    _indexes(con)
    end = date(2026, 1, 1)
    short = {"dates": [end], "returns": [0.01]}
    assert "only 1 sessions" in stress.conditional_vol(con, short, end=end)["note"]

    dates = [end + timedelta(days=i) for i in range(100)]
    returns = [(-0.02 if i % 3 == 0 else 0.01) for i in range(100)]
    con.executemany("INSERT INTO index_levels VALUES ('India VIX', ?, ?)", [
        (day, 10.0 + i) for i, day in enumerate(dates)
    ])
    from financial_brain.regime import brain
    monkeypatch.setattr(brain, "series", lambda _con: {day: "RISK_ON" if i < 50 else "RISK_OFF"
                                                        for i, day in enumerate(dates)})
    result = stress.conditional_vol(con, {"dates": dates, "returns": returns}, end=dates[-1])
    assert set(result["by_vix"]) == {"vix_low", "vix_mid", "vix_high"}
    assert result["vix_vol_multiplier"] > 0
    assert set(result["by_regime"]) == {"RISK_ON", "RISK_OFF"}
    con.close()


def test_conditional_volatility_omits_vix_breakdown_when_coverage_is_low(monkeypatch) -> None:
    con = duckdb.connect()
    _indexes(con)
    dates = [date(2026, 1, 1) + timedelta(days=i) for i in range(100)]
    con.executemany("INSERT INTO index_levels VALUES ('India VIX', ?, ?)", [
        (day, 15.0 + i) for i, day in enumerate(dates[:80])
    ])
    from financial_brain.regime import brain
    monkeypatch.setattr(brain, "series", lambda _con: {})
    result = stress.conditional_vol(con, {"dates": dates, "returns": [0.01] * 100}, end=dates[-1])
    assert "by_vix" not in result
    assert "by_regime" in result
    con.close()


def test_report_returns_no_history_and_full_capital_scaled_summary(monkeypatch) -> None:
    empty = {"dates": [], "returns": [], "coverage": []}
    monkeypatch.setattr(stress, "book_returns", lambda *_args, **_kwargs: empty)
    assert stress.report(None, {"A": 1.0}, end=date(2026, 1, 1)) == {
        "note": "no return history for these names"
    }

    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(41)]
    series = {"dates": days, "returns": [-0.01] * 41, "coverage": [1.0] * 41}
    monkeypatch.setattr(stress, "book_returns", lambda *_args, **_kwargs: series)
    monkeypatch.setattr(stress, "conditional_vol", lambda *_args, **_kwargs: {"overall_vol_annual": 0.1})
    monkeypatch.setattr(stress, "conditional_liquidity", lambda *_args, **_kwargs: {"names": 1})
    result = stress.report(None, {"A": 0.6, "B": 0.4}, end=date(2026, 1, 25), capital_inr=100_000)
    assert result["names"] == 2
    assert result["min_coverage"] == 1.0
    assert result["expected_shortfall_inr_21d"] == pytest.approx(-19_027.213177874168)
    assert result["worst_month_inr"] == pytest.approx(-19_027.213177874168)
