from __future__ import annotations

from datetime import date

import duckdb
import pytest

from financial_brain.risk import exposure


def _db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("""CREATE TABLE paper_trades (
        decision_id VARCHAR, isin VARCHAR, entry_date DATE, entry_price DOUBLE,
        weight DOUBLE, bucket VARCHAR, status VARCHAR, excess DOUBLE)""")
    con.execute("CREATE TABLE security_listings (isin VARCHAR, ticker VARCHAR)")
    con.execute("CREATE TABLE promoter_groups (member VARCHAR, group_id VARCHAR, anchor VARCHAR)")
    con.execute("CREATE TABLE security_lineage (lineage VARCHAR, isin VARCHAR)")
    con.execute("""CREATE TABLE features (
        lineage VARCHAR, business_date DATE, mom_12_1 DOUBLE, dist_52w_high DOUBLE,
        vol_60 DOUBLE, ret_20d DOUBLE, adv20 DOUBLE)""")
    return con


def _position(con, decision_id: str, isin: str, entry_date: date, weight: float,
              bucket: str | None, status: str = "open") -> None:
    con.execute("INSERT INTO paper_trades VALUES (?, ?, ?, 100, ?, ?, ?, 0)",
                [decision_id, isin, entry_date, weight, bucket, status])


def test_positions_open_book_and_historical_window_include_point_in_time_classification() -> None:
    con = _db()
    _position(con, "open", "A", date(2026, 1, 2), 0.6, "small")
    _position(con, "closed", "B", date(2026, 1, 3), 0.4, "large", status="closed")
    con.executemany("INSERT INTO security_listings VALUES (?, ?)", [("A", "AAA"), ("B", "BBB")])
    con.executemany("INSERT INTO promoter_groups VALUES (?, ?, ?)", [
        ("A", "group-1", "anchor-1"), ("B", "group-2", "anchor-2")
    ])

    open_book = exposure.positions(con, date(2026, 1, 4))
    window = exposure.positions(con, date(2026, 1, 4), window_days=3)

    assert [row["decision_id"] for row in open_book] == ["open"]
    assert open_book[0]["ticker"] == "AAA"
    assert open_book[0]["group_anchor"] == "anchor-1"
    assert {row["decision_id"] for row in window} == {"open", "closed"}
    con.close()


def test_share_reports_unclassified_weight_and_empty_or_zero_weight_books() -> None:
    book = [
        {"weight": 0.6, "group_anchor": "anchor-1", "group_id": "group-1", "bucket": "small"},
        {"weight": 0.4, "group_anchor": None, "group_id": None, "bucket": None},
    ]
    assert exposure.by_group(book) == {"UNCLASSIFIED": 0.4, "anchor-1": 0.6}
    assert exposure.by_tier(book) == {"UNCLASSIFIED": 0.4, "small": 0.6}
    assert exposure.by_group([]) == {}
    assert exposure.by_tier([{"weight": 0.0, "bucket": "micro"}]) == {}


def test_factor_tilts_scores_positions_against_their_entry_date_cross_section() -> None:
    con = _db()
    day = date(2026, 1, 2)
    book = [{"isin": "A", "entry_date": day}, {"isin": "B", "entry_date": day}]
    con.executemany("INSERT INTO security_lineage VALUES (?, ?)", [("la", "A"), ("lb", "B")])
    con.executemany("INSERT INTO features VALUES (?, ?, ?, ?, ?, ?, ?)", [
        ("la", day, 2, 2, 2, 2, 2), ("lb", day, 1, 1, 1, 1, 1)
    ])

    result = exposure.factor_tilts(con, book)

    assert result["_names_scored"] == 2
    assert result["mom_12_1"] == pytest.approx(0.5)
    assert result["adv20"] == pytest.approx(0.5)
    assert exposure.factor_tilts(con, []) == {}
    assert exposure.factor_tilts(con, [{"isin": "A", "entry_date": None}]) == {}
    con.close()


def test_report_surfaces_concentration_liquidity_factor_and_unavailable_industry() -> None:
    con = _db()
    day = date(2026, 1, 2)
    _position(con, "a", "A", day, 0.6, "small")
    _position(con, "b", "B", day, 0.4, "mega")
    con.executemany("INSERT INTO security_listings VALUES (?, ?)", [("A", "AAA"), ("B", "BBB")])
    con.executemany("INSERT INTO promoter_groups VALUES (?, ?, ?)", [
        ("A", "group-1", "anchor-1"), ("B", "group-1", "anchor-1")
    ])
    con.executemany("INSERT INTO security_lineage VALUES (?, ?)", [("la", "A"), ("lb", "B")])
    con.executemany("INSERT INTO features VALUES (?, ?, ?, ?, ?, ?, ?)", [
        ("la", day, 2, 2, 2, 2, 2), ("lb", day, 1, 1, 1, 1, 1)
    ])

    result = exposure.report(con, day)

    assert result["positions"] == 2
    assert result["gross_weight"] == pytest.approx(1.0)
    assert result["largest_group"] == ("anchor-1", 1.0)
    assert result["illiquid_share"] == pytest.approx(0.6)
    assert result["factor_tilts"]["_names_scored"] == 2
    assert result["by_industry"] is None
    assert result["industry_available"] is False
    assert result["names"][0]["ticker"] == "AAA"
    con.close()
