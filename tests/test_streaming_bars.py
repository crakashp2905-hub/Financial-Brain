from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from financial_brain.features.streaming_bars import (
    INTERVALS,
    MinuteOHLCV,
    StreamingBarError,
    StreamingOHLCVAggregator,
)

IST = ZoneInfo("Asia/Kolkata")
OPEN = datetime(2026, 11, 25, 9, 15, tzinfo=IST)
CLOSE = datetime(2026, 11, 25, 15, 30, tzinfo=IST)


def minute(index: int, *, available_delay: float = 0, event_id: str | None = None,
           instrument: str = "NIFTY") -> MinuteOHLCV:
    timestamp = OPEN + timedelta(minutes=index)
    price = 100.0 + index / 100
    return MinuteOHLCV(
        instrument, timestamp, timestamp + timedelta(seconds=available_delay),
        price, price + 0.5, price - 0.5, price + 0.1, 10.0 + index,
        event_id or f"{instrument}-{index}",
    )


def test_all_requested_streaming_intervals_emit_complete_session_bars():
    agg = StreamingOHLCVAggregator(
        instruments=("NIFTY",), session_open=OPEN, session_close=CLOSE)
    for index in range(375):
        assert agg.add(minute(index))

    bars = agg.advance(CLOSE)
    counts = {name: sum(row.interval == name for row in bars)
              for name, _ in INTERVALS}
    assert counts == {"1m": 375, "5m": 75, "15m": 25,
                      "30m": 13, "1h": 7, "1d": 1}
    assert all(row.complete for row in bars)
    assert all(row.observed_minutes == row.expected_minutes for row in bars)
    assert all(len(row.content_sha256) == 64 for row in bars)
    assert all(len(row.source_event_sha256s) == row.observed_minutes for row in bars)
    assert all(row.available_at <= row.finalized_at for row in bars)
    hourly_stub = next(row for row in bars if row.interval == "1h" and row.session_stub)
    assert (hourly_stub.actual_interval_minutes, hourly_stub.nominal_interval_minutes) == (15, 60)
    assert hourly_stub.start == datetime(2026, 11, 25, 15, 15, tzinfo=IST)


def test_only_finalizes_buckets_after_their_end_and_reports_missing_minutes():
    agg = StreamingOHLCVAggregator(
        instruments=("NIFTY",), session_open=OPEN, session_close=CLOSE)
    for index in (0, 1, 3):
        agg.add(minute(index))

    before_five = agg.advance(OPEN + timedelta(minutes=4))
    assert {row.interval for row in before_five} == {"1m"}
    assert all(row.end <= OPEN + timedelta(minutes=4) for row in before_five)

    closed = agg.advance(OPEN + timedelta(minutes=5))
    five = next(row for row in closed if row.interval == "5m")
    assert not five.complete
    assert five.observed_minutes == 3
    assert five.missing_minutes == (OPEN + timedelta(minutes=2),
                                    OPEN + timedelta(minutes=4))
    assert five.volume == sum(minute(i).volume for i in (0, 1, 3))
    assert five.open == minute(0).open
    assert five.close == minute(3).close


def test_unavailable_future_observation_does_not_enter_finalized_bar():
    agg = StreamingOHLCVAggregator(
        instruments=("NIFTY",), session_open=OPEN, session_close=CLOSE)
    agg.add(minute(0, available_delay=120))
    bars = agg.advance(OPEN + timedelta(minutes=1))
    one = next(row for row in bars if row.interval == "1m")
    assert one.observed_minutes == 0
    assert one.open is None and one.close is None and one.volume == 0
    assert one.missing_minutes == (OPEN,)
    with pytest.raises(StreamingBarError, match="after its event-time watermark"):
        agg.add(minute(0, event_id="late-copy"))


def test_duplicate_retries_are_idempotent_but_conflicting_minutes_fail():
    agg = StreamingOHLCVAggregator(
        instruments=("NIFTY",), session_open=OPEN, session_close=CLOSE)
    obs = minute(0)
    assert agg.add(obs)
    assert not agg.add(obs)
    with pytest.raises(StreamingBarError, match="reused with different"):
        agg.add(replace(obs, close=obs.close + 0.2))
    with pytest.raises(StreamingBarError, match="same instrument minute"):
        agg.add(minute(0, event_id="different-source-id"))
    agg.advance(OPEN + timedelta(minutes=1))
    assert not agg.add(obs)


def test_bar_digest_commits_to_each_source_minute_payload():
    first = StreamingOHLCVAggregator(instruments=("NIFTY",), session_open=OPEN,
                                    session_close=CLOSE, intervals=("1m",))
    second = StreamingOHLCVAggregator(instruments=("NIFTY",), session_open=OPEN,
                                     session_close=CLOSE, intervals=("1m",))
    source = minute(0)
    first.add(source)
    second.add(replace(source, close=source.close + 0.2))
    left = first.advance(OPEN + timedelta(minutes=1))[0]
    right = second.advance(OPEN + timedelta(minutes=1))[0]
    assert left.source_event_ids == right.source_event_ids
    assert left.source_event_sha256s != right.source_event_sha256s
    assert left.content_sha256 != right.content_sha256


def test_watermark_is_monotonic_and_input_scope_is_frozen():
    agg = StreamingOHLCVAggregator(
        instruments=("NIFTY",), session_open=OPEN, session_close=CLOSE)
    agg.advance(OPEN + timedelta(minutes=10))
    with pytest.raises(StreamingBarError, match="move backwards"):
        agg.advance(OPEN + timedelta(minutes=9))
    with pytest.raises(StreamingBarError, match="outside the frozen"):
        agg.add(minute(10, instrument="BANKNIFTY"))


def test_validation_rejects_naive_time_nonfinite_ohlc_and_invalid_session():
    with pytest.raises(StreamingBarError, match="timezone-aware"):
        MinuteOHLCV("NIFTY", datetime(2026, 11, 25, 9, 15), OPEN,
                    100, 101, 99, 100, 10, "x").normalized()
    with pytest.raises(StreamingBarError, match="finite numbers"):
        (minute(0).__class__("NIFTY", OPEN, OPEN, float("nan"), 101, 99, 100, 10, "x")
         .normalized())
    with pytest.raises(StreamingBarError, match="same-day"):
        StreamingOHLCVAggregator(instruments=("NIFTY",), session_open=OPEN,
                                 session_close=CLOSE + timedelta(days=1))
