from datetime import date, datetime, time, timedelta, timezone
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from financial_brain.forward_edge.clock import FixedClock
from financial_brain.forward_edge.data_permissions import (
    DataPermission, DataUse, PermissionStatus,
)
from financial_brain.forward_edge.market_data import KiteQuoteNormalizationError
from financial_brain.forward_edge.market_events import EventKind
from financial_brain.forward_edge.venue_calendar import Session, VenueCalendar
from financial_brain.providers.kite_stream import (
    KiteStreamError, KiteTickerStream, event_from_kite_tick,
)


NOW = datetime(2026, 11, 24, 4, 0, tzinfo=timezone.utc)


def permission(*, status=PermissionStatus.USE_ALLOWED):
    return DataPermission(
        source_id="KITE_CONNECT_READ_ONLY", use=DataUse.PAPER_SIMULATION,
        status=status, effective_from=date(2026, 11, 24) if status is PermissionStatus.USE_ALLOWED else None,
        effective_through=None,
        evidence_ref="tests/fixture-kite-paper-grant",
        reviewer="test-fixture" if status is PermissionStatus.USE_ALLOWED else None,
    )


def index_calendar(day=date(2026, 11, 24)):
    return VenueCalendar([
        Session("NSE", day, time(9, 15), time(15, 30), "REGULAR",
                "fixture-nse-session", "a" * 64,
                datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)),
    ], source_as_of=day)


class FakeTicker:
    MODE_FULL = "full-mode"

    def __init__(self, *_credentials):
        self.subscribed = []
        self.mode = None
        self.connected = False

    def connect(self, *, threaded):
        self.connected = threaded
        self.on_connect(self, {})

    def subscribe(self, tokens):
        self.subscribed = tokens

    def set_mode(self, mode, tokens):
        self.mode = (mode, tokens)

    def close(self):
        self.connected = False


def quote_tick(token, timestamp):
    return {
        "instrument_token": token, "mode": "full", "exchange_timestamp": timestamp,
        "last_price": 100.05, "last_traded_quantity": 2, "volume_traded": 500,
        "ohlc": {"open": 99, "high": 101, "low": 98, "close": 99.5},
        "depth": {
            "buy": [{"price": 100.0, "quantity": 20}],
            "sell": [{"price": 100.1, "quantity": 25}],
        },
    }


def test_kite_stream_subscribes_frozen_tokens_in_full_mode_and_normalizes_ticks():
    tickers = []

    def factory(*credentials):
        ticker = FakeTicker(*credentials)
        tickers.append(ticker)
        return ticker

    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE"},
        underlying_tokens={11}, option_tokens={22}, permission=permission(),
        clock=FixedClock(NOW), ticker_factory=factory,
        credentials_provider=lambda: ("key-hidden", "token-hidden"),
    )
    stream.start()
    ticker = tickers[0]
    assert ticker.subscribed == [11, 22]
    assert ticker.mode == (ticker.MODE_FULL, [11, 22])
    ticker.on_ticks(ticker, [quote_tick(11, NOW), quote_tick(22, NOW)])
    events = stream.drain_fresh_events(decision_time=NOW + timedelta(milliseconds=20),
                                       max_quote_age=timedelta(seconds=1))
    assert [event.instrument_id for event in events] == ["NSE:INFY", "NFO:INFY26NOV100CE"]
    assert all(event.source == "KITE_CONNECT_READ_ONLY" for event in events)
    assert stream.health()["entry_readiness"] == "READY"
    assert stream.health()["evidence_quality"] == "STREAM_HEALTHY_UNATTESTED"
    assert "token-hidden" not in repr(stream.health())
    stream.stop()


def test_kite_index_tick_needs_no_equity_volume_or_depth_and_preserves_clocks():
    tick = {"instrument_token": 33, "mode": "full", "exchange_timestamp": NOW,
            "last_price": 25123.4,
            "ohlc": {"open": 25000.0, "high": 25200.0, "low": 24900.0, "close": 25100.0}}
    received = NOW + timedelta(milliseconds=12)
    event = event_from_kite_tick(tick, token_to_instrument={33: "NSE:NIFTY 50"},
                                 received_at=received, index_tokens={33})

    assert event.kind is EventKind.TICK
    assert event.instrument_id == "NSE:NIFTY 50"
    assert event.event_time == NOW
    assert event.source_at == event.exchange_at == NOW
    assert event.received_at == event.available_at == received
    assert event.evidence_id and len(event.evidence_id) == 64
    assert event.payload["price"] == 25123.4
    assert event.payload["session_ohlc"] == {
        "open": 25000.0, "high": 25200.0, "low": 24900.0, "close": 25100.0,
    }
    assert "volume" not in event.payload and "depth" not in event.payload


def test_kite_stream_routes_index_packets_separately_from_equity_quotes():
    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE", 33: "NSE:NIFTY 50"},
        underlying_tokens={11, 33}, option_tokens={22}, index_tokens={33},
        index_maximum_gap=timedelta(minutes=1),
        index_calendar=index_calendar(),
        permission=permission(), clock=FixedClock(NOW), ticker_factory=FakeTicker,
        credentials_provider=lambda: ("key", "token"),
    )
    index_tick = {"instrument_token": 33, "mode": "full", "exchange_timestamp": NOW,
                  "last_price": 25123.4}
    stream._on_ticks(None, [quote_tick(11, NOW), index_tick])
    events = stream.drain_fresh_events(decision_time=NOW + timedelta(milliseconds=5),
                                       max_quote_age=timedelta(seconds=1))
    assert [(event.instrument_id, event.kind) for event in events] == [
        ("NSE:INFY", EventKind.QUOTE), ("NSE:NIFTY 50", EventKind.TICK),
    ]
    stream.stop()


def test_kite_stream_drains_index_ticks_into_source_bound_asof_bars():
    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE", 33: "NSE:NIFTY 50"},
        underlying_tokens={11, 33}, option_tokens={22}, index_tokens={33},
        index_maximum_gap=timedelta(minutes=1),
        index_calendar=index_calendar(),
        permission=permission(), clock=FixedClock(NOW), ticker_factory=FakeTicker,
        credentials_provider=lambda: ("key", "token"),
    )
    first = datetime(2026, 11, 24, 9, 15, 2, tzinfo=ZoneInfo("Asia/Kolkata"))
    ticks = [
        {"instrument_token": 33, "mode": "full",
         "exchange_timestamp": first + timedelta(minutes=index),
         "last_price": 25000.0 + index}
        for index in range(15)
    ]
    stream._on_ticks(None, ticks)
    emitted = stream.drain_index_bars(token=33, as_of=NOW)

    assert len(emitted) == 1
    assert emitted[0].instrument_id == "NSE:NIFTY 50"
    assert emitted[0].bar.source_type == "KITE_INDEX_TICKS"
    assert len(emitted[0].source_event_ids) == len(emitted[0].source_evidence_sha256) == 15
    assert emitted[0].emitted_at == NOW
    assert len(emitted[0].emission_sha256) == 64
    assert stream.drain_index_bars(token=33, as_of=NOW) == ()
    assert stream.health()["index_queue_depth"] == 0
    stream.stop()


def test_kite_stream_can_use_durable_index_bars_across_process_restarts(tmp_path):
    first = datetime(2026, 11, 24, 9, 15, 2, tzinfo=ZoneInfo("Asia/Kolkata"))
    ticks = [
        {"instrument_token": 33, "mode": "full",
         "exchange_timestamp": first + timedelta(minutes=index),
         "last_price": 25000.0 + index}
        for index in range(15)
    ]
    database = tmp_path / "kite-index.sqlite"
    connection = sqlite3.connect(database)
    kwargs = {
        "token_to_instrument": {11: "NSE:INFY", 22: "NFO:INFY26NOV100CE", 33: "NSE:NIFTY 50"},
        "underlying_tokens": {11, 33}, "option_tokens": {22}, "index_tokens": {33},
        "index_maximum_gap": timedelta(minutes=1), "index_calendar": index_calendar(),
        "permission": permission(),
        "clock": FixedClock(NOW), "ticker_factory": FakeTicker,
        "credentials_provider": lambda: ("key", "token"),
        "durable_index_connections": {33: connection},
        "index_session_id": "paper-run-2026-11-24", "index_session_date": date(2026, 11, 24),
    }
    stream = KiteTickerStream(**kwargs)
    stream._on_ticks(None, ticks[:14])
    assert stream.drain_index_bars(token=33, as_of=NOW) == ()
    connection.close()

    resumed_connection = sqlite3.connect(database)
    resumed_kwargs = {**kwargs, "durable_index_connections": {33: resumed_connection}}
    resumed = KiteTickerStream(**resumed_kwargs)
    resumed._on_ticks(None, ticks[14:])
    emitted = resumed.drain_index_bars(token=33, as_of=NOW)
    assert len(emitted) == 1
    resumed_connection.close()

    recovered_connection = sqlite3.connect(database)
    recovered_kwargs = {**kwargs, "durable_index_connections": {33: recovered_connection}}
    recovered = KiteTickerStream(**recovered_kwargs)
    recovered_emissions = recovered.drain_index_bars(token=33, as_of=NOW)
    assert [item.emission_sha256 for item in recovered_emissions] == [emitted[0].emission_sha256]
    recovered_connection.close()


def test_kite_index_drain_retains_batch_when_asof_rewinds_and_retries_it():
    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE", 33: "NSE:NIFTY 50"},
        underlying_tokens={11, 33}, option_tokens={22}, index_tokens={33},
        index_maximum_gap=timedelta(minutes=1),
        index_calendar=index_calendar(),
        permission=permission(), clock=FixedClock(NOW), ticker_factory=FakeTicker,
        credentials_provider=lambda: ("key", "token"),
    )
    first = datetime(2026, 11, 24, 9, 15, 2, tzinfo=ZoneInfo("Asia/Kolkata"))
    stream._on_ticks(None, [{"instrument_token": 33, "mode": "full",
                             "exchange_timestamp": first, "last_price": 25000.0}])
    assert stream.drain_index_bars(token=33, as_of=NOW) == ()

    stream._on_ticks(None, [{"instrument_token": 33, "mode": "full",
                             "exchange_timestamp": first + timedelta(minutes=1), "last_price": 25001.0}])
    with pytest.raises(KiteStreamError, match="cannot move backwards"):
        stream.drain_index_bars(token=33, as_of=NOW - timedelta(seconds=1))
    assert stream.health()["index_queue_depth"] == 1
    assert stream.drain_index_bars(token=33, as_of=NOW + timedelta(seconds=1)) == ()
    assert stream.health()["index_queue_depth"] == 0
    stream.stop()


def test_kite_index_tick_rejects_bad_level_without_falling_back_to_quote_schema():
    tick = {"instrument_token": 33, "mode": "full", "exchange_timestamp": NOW,
            "last_price": 0}
    with pytest.raises(KiteQuoteNormalizationError, match="positive finite INR level"):
        event_from_kite_tick(tick, token_to_instrument={33: "NSE:NIFTY 50"},
                             received_at=NOW, index_tokens={33})


def test_kite_stream_fails_closed_without_effective_paper_permission():
    with pytest.raises(KiteStreamError, match="effective Kite PAPER_SIMULATION permission"):
        KiteTickerStream(
            token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE"},
            underlying_tokens={11}, option_tokens={22},
            permission=permission(status=PermissionStatus.UNKNOWN_RIGHTS),
            clock=FixedClock(NOW), ticker_factory=FakeTicker,
            credentials_provider=lambda: ("key", "token"),
        )


def test_kite_stream_closes_socket_and_discards_ticks_after_permission_expiry():
    class MutableClock:
        value = NOW

        def now(self):
            return self.value

    clock = MutableClock()
    grant = DataPermission(
        source_id="KITE_CONNECT_READ_ONLY", use=DataUse.PAPER_SIMULATION,
        status=PermissionStatus.USE_ALLOWED, effective_from=date(2026, 11, 24),
        effective_through=date(2026, 11, 24), evidence_ref="tests/fixture-kite-paper-grant",
        reviewer="test-fixture",
    )
    tickers = []

    def factory(*credentials):
        ticker = FakeTicker(*credentials)
        tickers.append(ticker)
        return ticker

    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE"},
        underlying_tokens={11}, option_tokens={22}, permission=grant,
        clock=clock, ticker_factory=factory,
        credentials_provider=lambda: ("key", "token"),
    )
    stream.start()
    assert tickers[0].connected

    # 2026-11-25 00:00 UTC is after midnight IST and beyond the grant's final date.
    clock.value = datetime(2026, 11, 25, 0, 0, tzinfo=timezone.utc)
    tickers[0].on_ticks(tickers[0], [quote_tick(11, clock.value)])

    assert not tickers[0].connected
    assert stream.drain_fresh_events(
        decision_time=clock.value, max_quote_age=timedelta(seconds=5)) == []
    health = stream.health()
    assert health["state"] == "RIGHTS_BLOCKED"
    assert health["entry_readiness"] == "NO_ENTRY"
    assert "data_permission_expired" in health["no_entry_reasons"]


def test_kite_stream_discards_stale_source_quotes_even_when_locally_receipted_now():
    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE"},
        underlying_tokens={11}, option_tokens={22}, permission=permission(),
        clock=FixedClock(NOW), ticker_factory=FakeTicker,
        credentials_provider=lambda: ("key", "token"),
    )
    stream._on_ticks(None, [quote_tick(11, NOW - timedelta(seconds=2))])
    assert stream.drain_fresh_events(decision_time=NOW, max_quote_age=timedelta(milliseconds=500)) == []
    assert stream.health()["stale"] == 1
    assert stream.health()["entry_readiness"] == "NO_ENTRY"
    assert "stale_events_discarded" in stream.health()["no_entry_reasons"]
    assert stream.health()["evidence_quality"] == "DEGRADED"


def test_kite_stream_reconnect_or_queue_drop_forces_no_entry():
    stream = KiteTickerStream(
        token_to_instrument={11: "NSE:INFY", 22: "NFO:INFY26NOV100CE"},
        underlying_tokens={11}, option_tokens={22}, permission=permission(),
        clock=FixedClock(NOW), ticker_factory=FakeTicker,
        credentials_provider=lambda: ("key", "token"), queue_capacity=1,
    )
    stream._on_ticks(None, [quote_tick(11, NOW), quote_tick(11, NOW)])
    assert stream.health()["queue_dropped"] == 1
    assert stream.health()["entry_readiness"] == "NO_ENTRY"
    assert "queue_events_dropped" in stream.health()["no_entry_reasons"]
    stream._on_reconnect(None, 1)
    assert stream.health()["entry_readiness"] == "NO_ENTRY"
    assert "stream_state_reconnecting" in stream.health()["no_entry_reasons"]
