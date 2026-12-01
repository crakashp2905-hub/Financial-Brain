from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from datetime import time as wall_time
from zoneinfo import ZoneInfo

import pytest

from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.venue_calendar import Session, VenueCalendar
from financial_brain.forecasting.index_market import (
    IndexCatalogue,
    IndexMarketError,
    IndexMinute,
    IndexRecord,
    IndexTickBarAggregator,
    DurableIndexTickBarAggregator,
    ListedOptionContract,
    OptionableIndexRecord,
    build_15m_bars,
    build_15m_bars_from_kite_ticks,
    direction_label,
    forward_return,
    forward_targets,
    summarize_forward_distributions,
)

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 11, 25)


def sample_index(**kwargs) -> IndexRecord:
    values = {"canonical_id": "NIFTY50", "name": "Nifty 50", "provider_symbol": "NIFTY 50",
              "provider_token": 256265, "exchange": "NSE", "family": "BROAD_MARKET",
              "publication_clock": "Asia/Kolkata", "valid_from": date(2010, 1, 1)}
    return IndexRecord(**(values | kwargs))


def minute_rows(count: int, *, start_minute: int = 15, base: float = 25000.0,
                delayed_last: bool = False) -> list[IndexMinute]:
    start = datetime(2026, 11, 25, 9, start_minute, tzinfo=IST)
    rows = []
    for n in range(count):
        ts = start + timedelta(minutes=n)
        px = base + n
        available = ts + timedelta(seconds=2)
        if delayed_last and n == count - 1:
            available += timedelta(minutes=1)
        rows.append(IndexMinute(ts, available, px, px + 1, px - 1, px + 0.5))
    return rows


def index_ticks(count: int = 15, *, start_time=wall_time(9, 15)) -> list[MarketEvent]:
    start = datetime.combine(date(2026, 11, 25), start_time, tzinfo=IST) + timedelta(seconds=2)
    rows = []
    for n in range(count):
        observed = start + timedelta(minutes=n)
        available = observed + timedelta(milliseconds=250)
        rows.append(MarketEvent(
            f"index-tick-{n}", EventKind.TICK, "NSE", "NSE:NIFTY 50",
            observed.astimezone(timezone.utc), available.astimezone(timezone.utc),
            available.astimezone(timezone.utc),
            {"price": 25000.0 + n, "schema": "KITE_INDEX_TICK_V1"},
            "KITE_CONNECT_READ_ONLY", evidence_id=f"{n + 1:064x}",
            source_at=observed.astimezone(timezone.utc),
            exchange_at=observed.astimezone(timezone.utc),
        ))
    return rows


def test_catalogue_separates_index_universe_from_optionable_indices() -> None:
    option = OptionableIndexRecord("NIFTY50", "NIFTY", "NFO", "a" * 64, date(2026, 1, 1))
    catalogue = IndexCatalogue([sample_index()], [option])
    assert catalogue.index_at("NIFTY50", DAY).provider_token == 256265
    assert catalogue.is_optionable_at("NIFTY50", DAY)
    assert not catalogue.is_optionable_at("NIFTY50", date(2025, 1, 1))


def test_option_resolution_uses_only_exact_listed_snapshot_contracts_and_fails_closed():
    source_hash = "a" * 64
    optionable = OptionableIndexRecord("NIFTY50", "NIFTY", "NFO", source_hash, date(2026, 1, 1))
    call = ListedOptionContract(
        "NIFTY50", "NIFTY", "NFO", "NIFTY26NOV25000CE", 12345,
        date(2026, 11, 26), 25000.0, "CE", 25, 0.05, source_hash)
    expired = ListedOptionContract(
        "NIFTY50", "NIFTY", "NFO", "NIFTY26NOV20000PE", 12346,
        date(2026, 11, 24), 20000.0, "PE", 25, 0.05, source_hash)
    catalogue = IndexCatalogue([sample_index()], [optionable], [call, expired])

    resolution = catalogue.resolve_options("NIFTY50", DAY)
    assert resolution.status == "CONTRACTS_AVAILABLE"
    assert resolution.contracts == (call,)

    no_listing = IndexCatalogue([sample_index()], [optionable])
    unavailable = no_listing.resolve_options("NIFTY50", DAY)
    assert unavailable.status == "NO_OPTION_TRADE"
    assert unavailable.contracts == ()
    assert unavailable.reason == "no_currently_listed_contract_in_source_snapshot"


def test_option_contract_must_match_an_optionable_underlying_and_source_hash():
    record = ListedOptionContract(
        "NIFTY50", "NIFTY", "NFO", "NIFTY26NOV25000CE", 12345,
        date(2026, 11, 26), 25000.0, "CE", 25, 0.05, "b" * 64)
    with pytest.raises(IndexMarketError, match="match an effective optionability"):
        IndexCatalogue([sample_index()], [], [record])


def test_catalogue_rejects_overlapping_effective_ranges() -> None:
    old = sample_index(valid_to=date(2026, 6, 30))
    new = sample_index(name="Renamed", valid_from=date(2026, 6, 1))
    with pytest.raises(IndexMarketError, match="overlap"):
        IndexCatalogue([old, new], [])


def test_15m_index_bars_require_complete_minutes_and_available_cutoff() -> None:
    complete = minute_rows(15)
    incomplete = minute_rows(14, start_minute=30)
    delayed = minute_rows(15, start_minute=45, delayed_last=True)
    bars = build_15m_bars(complete + incomplete + delayed,
                          as_of=datetime(2026, 11, 25, 10, 0, tzinfo=IST))
    assert len(bars) == 1
    assert bars[0].start == datetime(2026, 11, 25, 9, 15, tzinfo=IST)
    assert bars[0].end == datetime(2026, 11, 25, 9, 30, tzinfo=IST)
    assert bars[0].minute_count == 15


def test_15m_cutoff_never_emits_still_open_bar() -> None:
    with_open_bar = minute_rows(15) + minute_rows(15, start_minute=30)
    bars = build_15m_bars(with_open_bar, as_of=datetime(2026, 11, 25, 9, 44, tzinfo=IST))
    assert len(bars) == 1


def test_live_kite_index_ticks_build_asof_bar_with_explicit_coverage_provenance():
    ticks = index_ticks()
    bars = build_15m_bars_from_kite_ticks(
        list(reversed(ticks)) + [ticks[0]], instrument_id="NSE:NIFTY 50",
        as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST), maximum_gap=timedelta(minutes=1))

    assert len(bars) == 1
    bar = bars[0]
    assert bar.start == datetime(2026, 11, 25, 9, 15, tzinfo=IST)
    assert bar.end == datetime(2026, 11, 25, 9, 30, tzinfo=IST)
    assert (bar.open, bar.high, bar.low, bar.close) == (25000.0, 25014.0, 25000.0, 25014.0)
    assert bar.minute_count == 15
    assert bar.source_type == "KITE_INDEX_TICKS"


def test_live_index_bar_builder_uses_sourced_special_session_and_skips_holiday():
    day = date(2026, 11, 25)
    calendar = VenueCalendar([
        Session("NSE", day, wall_time(10, 0), wall_time(10, 15), "SPECIAL",
                "fixture-special-session", "a" * 64,
                datetime(2026, 11, 24, 12, 0, tzinfo=IST))], source_as_of=day)
    special_ticks = index_ticks(start_time=wall_time(10, 0))
    bars = build_15m_bars_from_kite_ticks(
        special_ticks, instrument_id="NSE:NIFTY 50",
        as_of=datetime(2026, 11, 25, 10, 15, tzinfo=IST),
        maximum_gap=timedelta(minutes=1), calendar=calendar)
    assert [(bar.start, bar.end) for bar in bars] == [(
        datetime(2026, 11, 25, 10, 0, tzinfo=IST),
        datetime(2026, 11, 25, 10, 15, tzinfo=IST))]

    holiday_calendar = VenueCalendar([], source_as_of=day)
    assert build_15m_bars_from_kite_ticks(
        index_ticks(), instrument_id="NSE:NIFTY 50",
        as_of=datetime(2026, 11, 25, 10, 0, tzinfo=IST),
        maximum_gap=timedelta(minutes=1), calendar=holiday_calendar) == []


def test_live_index_bar_builder_fails_closed_beyond_calendar_horizon():
    calendar = VenueCalendar([], source_as_of=date(2026, 11, 24))
    with pytest.raises(IndexMarketError, match="outside sourced calendar coverage"):
        build_15m_bars_from_kite_ticks(
            index_ticks(), instrument_id="NSE:NIFTY 50",
            as_of=datetime(2026, 11, 25, 10, 0, tzinfo=IST),
            maximum_gap=timedelta(minutes=1), calendar=calendar)


@pytest.mark.parametrize(
    "ticks,as_of,max_gap",
    [
        (index_ticks()[:7] + index_ticks()[8:], datetime(2026, 11, 25, 9, 30, tzinfo=IST),
         timedelta(minutes=1)),
        (index_ticks(), datetime(2026, 11, 25, 9, 29, 59, tzinfo=IST), timedelta(minutes=1)),
        (index_ticks(), datetime(2026, 11, 25, 9, 30, tzinfo=IST), timedelta(seconds=30)),
    ],
)
def test_live_index_tick_bars_fail_closed_on_missing_minute_cutoff_or_gap(ticks, as_of, max_gap):
    assert build_15m_bars_from_kite_ticks(
        ticks, instrument_id="NSE:NIFTY 50", as_of=as_of, maximum_gap=max_gap) == []


def test_live_index_tick_bars_require_normalized_packet_evidence_and_single_instrument():
    ticks = index_ticks()
    malformed = MarketEvent(
        "foreign", EventKind.TICK, "NSE", "NSE:NIFTY 50", ticks[0].event_time,
        ticks[0].received_at, ticks[0].available_at, {"price": 25000.0}, "SYNTHETIC")
    with pytest.raises(IndexMarketError, match="normalized Kite index schema"):
        build_15m_bars_from_kite_ticks(
            [malformed], instrument_id="NSE:NIFTY 50",
            as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST), maximum_gap=timedelta(minutes=1))
    with pytest.raises(IndexMarketError, match="another instrument"):
        build_15m_bars_from_kite_ticks(
            [ticks[0]], instrument_id="NSE:BANK NIFTY",
            as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST), maximum_gap=timedelta(minutes=1))


def test_live_index_aggregator_commits_batches_atomically_and_never_revises_emitted_bars():
    ticks = index_ticks()
    aggregator = IndexTickBarAggregator(instrument_id="NSE:NIFTY 50",
                                        maximum_gap=timedelta(minutes=1))
    malformed = MarketEvent(
        "wrong-instrument", EventKind.TICK, "NSE", "NSE:BANK NIFTY", ticks[0].event_time,
        ticks[0].received_at, ticks[0].available_at,
        {"price": 25000.0, "schema": "KITE_INDEX_TICK_V1"}, "KITE_CONNECT_READ_ONLY",
        evidence_id="f" * 64)
    with pytest.raises(IndexMarketError, match="another instrument"):
        aggregator.ingest(ticks[:10] + [malformed],
                          as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST))

    assert aggregator.ingest(ticks[:14],
                             as_of=datetime(2026, 11, 25, 9, 29, tzinfo=IST)) == ()
    emitted = aggregator.ingest(ticks[14:],
                                as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST))
    assert len(emitted) == 1
    assert aggregator.ingest(ticks, as_of=datetime(2026, 11, 25, 9, 31, tzinfo=IST)) == ()
    assert aggregator.late_events_rejected == 15


def test_durable_index_aggregator_recovers_partial_window_and_emits_after_restart(tmp_path):
    ticks = index_ticks()
    database = tmp_path / "index-bars.sqlite"
    connection = sqlite3.connect(database)
    first = DurableIndexTickBarAggregator(
        connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    assert first.process(ticks[:14], as_of=datetime(2026, 11, 25, 9, 29, tzinfo=IST)) == ()
    connection.close()

    recovered_connection = sqlite3.connect(database)
    recovered = DurableIndexTickBarAggregator(
        recovered_connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    emitted = recovered.process(ticks[14:], as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST))
    assert len(emitted) == 1
    assert len(recovered.emissions()) == 1
    assert recovered.process(ticks[14:], as_of=datetime(2026, 11, 25, 9, 30, tzinfo=IST)) == ()
    recovered_connection.close()

    final_connection = sqlite3.connect(database)
    final = DurableIndexTickBarAggregator(
        final_connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    assert [item.emission_sha256 for item in final.emissions()] == [emitted[0].emission_sha256]
    final_connection.close()


def test_durable_index_aggregator_rejects_cross_session_data(tmp_path):
    connection = sqlite3.connect(tmp_path / "index-bars.sqlite")
    aggregator = DurableIndexTickBarAggregator(
        connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    with pytest.raises(IndexMarketError, match="frozen session date"):
        aggregator.process(index_ticks()[:1], as_of=datetime(2026, 11, 26, 9, 29, tzinfo=IST))
    connection.close()


def test_durable_index_aggregator_rolls_back_state_when_audit_insert_fails(tmp_path):
    ticks = index_ticks()
    connection = sqlite3.connect(tmp_path / "index-bars.sqlite")
    aggregator = DurableIndexTickBarAggregator(
        connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    connection.execute("""CREATE TRIGGER fail_index_batch BEFORE INSERT ON runner_audit_log
                         BEGIN SELECT RAISE(ABORT, 'injected journal failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected journal failure"):
        aggregator.process(ticks[:14], as_of=datetime(2026, 11, 25, 9, 29, tzinfo=IST))
    assert aggregator.as_of is None
    connection.execute("DROP TRIGGER fail_index_batch")
    assert aggregator.process(ticks[:14], as_of=datetime(2026, 11, 25, 9, 29, tzinfo=IST)) == ()
    connection.close()


def test_durable_index_aggregator_detects_audit_payload_tampering(tmp_path):
    connection = sqlite3.connect(tmp_path / "index-bars.sqlite")
    aggregator = DurableIndexTickBarAggregator(
        connection, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
        session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    aggregator.process(index_ticks()[:14], as_of=datetime(2026, 11, 25, 9, 29, tzinfo=IST))
    connection.executescript("DROP TRIGGER runner_audit_no_update;")
    connection.execute("UPDATE runner_audit_log SET record_json='{}'")
    connection.commit()
    connection.close()

    corrupted = sqlite3.connect(tmp_path / "index-bars.sqlite")
    with pytest.raises(IndexMarketError, match="recovery failed"):
        DurableIndexTickBarAggregator(
            corrupted, session_id="nifty-2026-11-25", instrument_id="NSE:NIFTY 50",
            session_date=date(2026, 11, 25), maximum_gap=timedelta(minutes=1))
    corrupted.close()


def test_forward_return_and_frozen_noise_labels() -> None:
    bars = build_15m_bars(minute_rows(45), as_of=datetime(2026, 11, 25, 10, 0, tzinfo=IST))
    assert forward_return(bars, 0) > 0
    assert direction_label(0.002, noise_threshold=0.001) == "UP"
    assert direction_label(-0.002, noise_threshold=0.001) == "DOWN"
    assert direction_label(0.0005, noise_threshold=0.001) == "FLAT"


def test_invalid_or_noncontiguous_label_inputs_fail_closed() -> None:
    bars = build_15m_bars(minute_rows(45), as_of=datetime(2026, 11, 25, 10, 0, tzinfo=IST))
    with pytest.raises(IndexMarketError, match="positive frozen"):
        direction_label(0.1, noise_threshold=0)
    with pytest.raises(IndexMarketError, match="contiguous"):
        forward_return([bars[0], bars[2]], 0)


def test_forward_targets_separate_intraday_horizons_from_session_close() -> None:
    bars = build_15m_bars(minute_rows(375),
                          as_of=datetime(2026, 11, 25, 15, 31, tzinfo=IST))
    rows = forward_targets(bars)
    assert len(rows) == 25
    first = rows[0]
    assert first.return_15m == pytest.approx(bars[1].close / bars[0].close - 1)
    assert first.label_end_15m == bars[1].end
    assert first.return_30m == pytest.approx(bars[2].close / bars[0].close - 1)
    assert first.label_end_30m == bars[2].end
    assert first.return_60m == pytest.approx(bars[4].close / bars[0].close - 1)
    assert first.label_end_60m == bars[4].end
    assert first.return_close == pytest.approx(bars[-1].close / bars[0].close - 1)
    assert first.label_end_close == bars[-1].end
    assert rows[-1].return_close is None
    assert rows[-1].label_end_close is None
    distributions = summarize_forward_distributions(rows)
    assert distributions["descriptive_only"] is True
    assert distributions["15m"]["n"] == 24
    assert distributions["close"]["n"] == 24
    assert distributions["close"]["missing"] == 1
    assert distributions["close"]["q05"] <= distributions["close"]["median"]


def test_close_target_is_missing_when_complete_session_close_bar_is_absent() -> None:
    bars = build_15m_bars(minute_rows(360),
                          as_of=datetime(2026, 11, 25, 15, 31, tzinfo=IST))
    rows = forward_targets(bars)
    assert rows[0].return_15m is not None
    assert rows[0].return_close is None
    assert rows[0].label_end_close is None
