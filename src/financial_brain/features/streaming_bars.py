"""Session-scoped streaming OHLCV aggregation with explicit gaps and finalization.

The aggregator consumes already-normalized one-minute OHLCV observations. It never fills a
missing minute or revises an emitted bar. Callers advance a monotonically increasing event-time
watermark only after their chosen lateness allowance. A bar records both its nominal interval and
the actual session-truncated duration, its missing minute timestamps, source event identities,
availability time, and finalization watermark.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
INTERVALS: tuple[tuple[str, int | None], ...] = (
    ("1m", 1), ("5m", 5), ("15m", 15), ("30m", 30), ("1h", 60), ("1d", None),
)
DEFAULT_INTERVALS = ("1m", "5m", "15m", "30m", "1h", "1d")


class StreamingBarError(ValueError):
    """Invalid market minute, session, duplicate, or watermark transition."""


def _ist(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise StreamingBarError(f"{field} must be timezone-aware")
    return value.astimezone(IST)


@dataclass(frozen=True, slots=True)
class MinuteOHLCV:
    instrument_id: str
    timestamp: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    source_event_id: str

    def normalized(self) -> "MinuteOHLCV":
        if not self.instrument_id.strip() or not self.source_event_id.strip():
            raise StreamingBarError("instrument and source event identity are required")
        timestamp = _ist(self.timestamp, "minute timestamp")
        available = _ist(self.available_at, "minute availability")
        if timestamp.second or timestamp.microsecond:
            raise StreamingBarError("minute timestamp must be aligned to whole minutes")
        if available < timestamp:
            raise StreamingBarError("minute cannot be available before its source timestamp")
        values = (self.open, self.high, self.low, self.close, self.volume)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in values):
            raise StreamingBarError("OHLCV values must be finite numbers")
        if (min(self.open, self.high, self.low, self.close) <= 0 or self.volume < 0
                or self.high < max(self.open, self.close, self.low)
                or self.low > min(self.open, self.close, self.high)):
            raise StreamingBarError("minute OHLCV values are inconsistent")
        return MinuteOHLCV(self.instrument_id.strip(), timestamp, available,
                           float(self.open), float(self.high), float(self.low),
                           float(self.close), float(self.volume), self.source_event_id.strip())


@dataclass(frozen=True, slots=True)
class StreamingBar:
    instrument_id: str
    interval: str
    start: datetime
    end: datetime
    nominal_interval_minutes: int
    actual_interval_minutes: int
    expected_minutes: int
    observed_minutes: int
    missing_minutes: tuple[datetime, ...]
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float
    source_event_ids: tuple[str, ...]
    source_event_sha256s: tuple[str, ...]
    available_at: datetime | None
    finalized_at: datetime
    complete: bool
    session_stub: bool
    content_sha256: str


class StreamingOHLCVAggregator:
    """Aggregate one exchange session; instantiate one per session and instrument universe."""

    def __init__(self, *, instruments: tuple[str, ...], session_open: datetime,
                 session_close: datetime,
                 intervals: tuple[str, ...] = DEFAULT_INTERVALS) -> None:
        self.session_open = _ist(session_open, "session_open")
        self.session_close = _ist(session_close, "session_close")
        if (self.session_open.second or self.session_open.microsecond
                or self.session_close.second or self.session_close.microsecond
                or self.session_close <= self.session_open
                or self.session_open.date() != self.session_close.date()):
            raise StreamingBarError("session must have ordered, same-day, whole-minute bounds")
        duration_seconds = (self.session_close - self.session_open).total_seconds()
        if duration_seconds % 60:
            raise StreamingBarError("session duration must be a whole number of minutes")
        if not instruments or any(not value.strip() for value in instruments):
            raise StreamingBarError("the frozen instrument universe is required")
        if len(set(instruments)) != len(instruments):
            raise StreamingBarError("instrument identities must be unique")
        supported = {name for name, _ in INTERVALS}
        if not intervals or len(set(intervals)) != len(intervals) or set(intervals) - supported:
            raise StreamingBarError("intervals must be a unique subset of supported horizons")
        self.instruments = tuple(sorted(value.strip() for value in instruments))
        self.intervals = tuple(name for name, _ in INTERVALS if name in intervals)
        self._minutes: dict[tuple[str, datetime], MinuteOHLCV] = {}
        self._source_ids: dict[str, str] = {}
        self._next_offset = {
            (instrument, interval): 0
            for instrument in self.instruments for interval in self.intervals
        }
        self._watermark: datetime | None = None

    @property
    def watermark(self) -> datetime | None:
        return self._watermark

    def add(self, observation: MinuteOHLCV) -> bool:
        """Add a source minute. Exact same-event retries are idempotent; revisions are refused."""
        row = observation.normalized()
        if row.instrument_id not in self.instruments:
            raise StreamingBarError("minute instrument is outside the frozen session universe")
        if not self.session_open <= row.timestamp < self.session_close:
            raise StreamingBarError("minute timestamp is outside the configured session")
        payload = {"instrument_id": row.instrument_id, "timestamp": row.timestamp.isoformat(),
                   "available_at": row.available_at.isoformat(), "open": row.open,
                   "high": row.high, "low": row.low, "close": row.close,
                   "volume": row.volume, "source_event_id": row.source_event_id}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        old_digest = self._source_ids.get(row.source_event_id)
        if old_digest is not None:
            if old_digest != digest:
                raise StreamingBarError("source event identity was reused with different minute data")
            return False
        if self._watermark is not None and row.timestamp + timedelta(minutes=1) <= self._watermark:
            raise StreamingBarError("late minute arrived after its event-time watermark was finalized")
        key = (row.instrument_id, row.timestamp)
        if key in self._minutes:
            raise StreamingBarError("conflicting source events target the same instrument minute")
        self._source_ids[row.source_event_id] = digest
        self._minutes[key] = row
        return True

    def advance(self, watermark: datetime) -> tuple[StreamingBar, ...]:
        """Finalize all interval buckets whose end is at/before the monotonic watermark."""
        cutoff = _ist(watermark, "watermark")
        if self._watermark is not None and cutoff < self._watermark:
            raise StreamingBarError("watermark cannot move backwards")
        if cutoff < self.session_open:
            raise StreamingBarError("watermark cannot precede the session open")
        cutoff = min(cutoff, self.session_close)
        emitted: list[StreamingBar] = []
        session_minutes = int((self.session_close - self.session_open).total_seconds() // 60)
        for instrument in self.instruments:
            for interval in self.intervals:
                nominal = dict(INTERVALS)[interval]
                size = session_minutes if nominal is None else nominal
                progress_key = (instrument, interval)
                offset = self._next_offset[progress_key]
                while offset < session_minutes:
                    start = self.session_open + timedelta(minutes=offset)
                    duration = min(size, session_minutes - offset)
                    end = start + timedelta(minutes=duration)
                    if end > cutoff:
                        break
                    emitted.append(self._build_bar(
                        instrument, interval, start, end,
                        size if nominal is None else nominal, duration, cutoff))
                    offset += size
                self._next_offset[progress_key] = offset
        self._watermark = cutoff
        return tuple(sorted(emitted, key=lambda row: (
            row.end, next(index for index, (name, _) in enumerate(INTERVALS)
                          if name == row.interval), row.instrument_id)))

    def _build_bar(self, instrument: str, interval: str, start: datetime, end: datetime,
                   nominal_minutes: int, actual_minutes: int, finalized_at: datetime) -> StreamingBar:
        expected_times = tuple(start + timedelta(minutes=index)
                               for index in range(actual_minutes))
        observations = [self._minutes[(instrument, timestamp)] for timestamp in expected_times
                        if (instrument, timestamp) in self._minutes
                        and self._minutes[(instrument, timestamp)].available_at <= finalized_at]
        present = {row.timestamp for row in observations}
        missing = tuple(timestamp for timestamp in expected_times if timestamp not in present)
        observations.sort(key=lambda row: row.timestamp)
        source_ids = tuple(row.source_event_id for row in observations)
        source_hashes = tuple(self._source_ids[row.source_event_id] for row in observations)
        open_price = observations[0].open if observations else None
        high = max((row.high for row in observations), default=None)
        low = min((row.low for row in observations), default=None)
        close = observations[-1].close if observations else None
        volume = sum(row.volume for row in observations)
        available_at = max((row.available_at for row in observations), default=None)
        payload = {
            "instrument_id": instrument, "interval": interval, "start": start.isoformat(),
            "end": end.isoformat(), "nominal_interval_minutes": nominal_minutes,
            "actual_interval_minutes": actual_minutes, "expected_minutes": actual_minutes,
            "observed_minutes": len(observations),
            "missing_minutes": [value.isoformat() for value in missing],
            "open": open_price, "high": high, "low": low, "close": close,
            "volume": volume, "source_event_ids": source_ids,
            "source_event_sha256s": source_hashes,
            "available_at": available_at.isoformat() if available_at else None,
            "finalized_at": finalized_at.isoformat(), "complete": not missing,
            "session_stub": actual_minutes < nominal_minutes,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                           allow_nan=False).encode()).hexdigest()
        return StreamingBar(
            instrument, interval, start, end, nominal_minutes, actual_minutes,
            actual_minutes, len(observations), missing, open_price, high, low, close,
            volume, source_ids, source_hashes, available_at, finalized_at, not missing,
            actual_minutes < nominal_minutes, digest)


__all__ = ["INTERVALS", "MinuteOHLCV", "StreamingBar", "StreamingBarError",
           "StreamingOHLCVAggregator"]
