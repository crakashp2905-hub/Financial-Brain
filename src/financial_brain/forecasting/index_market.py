"""Point-in-time index catalogue and complete 15-minute index bars.

This is a pure data-contract layer. It does not fetch Kite/NSE data or infer optionability;
callers must supply effective-dated records from an authorized instrument snapshot.
Index packets have no required equity volume/depth fields.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isfinite
from typing import Sequence
from zoneinfo import ZoneInfo

from financial_brain.forward_edge.durable import DurableJournalError, DurableSessionJournal
from financial_brain.forward_edge.market_events import EventKind, MarketEvent
from financial_brain.forward_edge.venue_calendar import CalendarError, VenueCalendar

IST = ZoneInfo("Asia/Kolkata")
BAR = timedelta(minutes=15)
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)


class IndexMarketError(ValueError):
    """Invalid point-in-time index metadata, bars, or labels."""


@dataclass(frozen=True)
class IndexTickBarEmission:
    """Immutable bar plus exact source tick identities and the local emission clock."""

    instrument_id: str
    bar: IndexBar15m
    source_event_ids: tuple[str, ...]
    source_evidence_sha256: tuple[str, ...]
    emitted_at: datetime
    emission_sha256: str


@dataclass(frozen=True)
class IndexRecord:
    canonical_id: str
    name: str
    provider_symbol: str
    provider_token: int
    exchange: str
    family: str
    publication_clock: str
    valid_from: date
    valid_to: date | None = None
    history_from: date | None = None
    history_to: date | None = None

    def __post_init__(self) -> None:
        if not all((self.canonical_id, self.name, self.provider_symbol, self.exchange,
                    self.family, self.publication_clock)) or self.provider_token <= 0:
            raise IndexMarketError("index identity, clock and positive provider token are required")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise IndexMarketError("index effective interval is inverted")
        if self.history_from and self.history_to and self.history_to < self.history_from:
            raise IndexMarketError("index history interval is inverted")


@dataclass(frozen=True)
class OptionableIndexRecord:
    canonical_id: str
    underlying: str
    exchange: str
    source_snapshot_sha256: str
    valid_from: date
    valid_to: date | None = None

    def __post_init__(self) -> None:
        if not all((self.canonical_id, self.underlying, self.exchange)):
            raise IndexMarketError("optionable index identity is required")
        if len(self.source_snapshot_sha256) != 64 or any(
                c not in "0123456789abcdef" for c in self.source_snapshot_sha256):
            raise IndexMarketError("optionability needs a lowercase SHA-256 source snapshot")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise IndexMarketError("optionability effective interval is inverted")


@dataclass(frozen=True)
class ListedOptionContract:
    """One observed listed option from a source snapshot; never synthesized from an index."""

    canonical_id: str
    underlying: str
    exchange: str
    tradingsymbol: str
    instrument_token: int
    expiry: date
    strike: float
    right: str
    lot_size: int
    tick_size: float
    source_snapshot_sha256: str

    def __post_init__(self) -> None:
        if not all((self.canonical_id, self.underlying, self.exchange, self.tradingsymbol)):
            raise IndexMarketError("listed contract requires exact source identifiers")
        if self.instrument_token <= 0 or self.lot_size <= 0:
            raise IndexMarketError("listed contract token and lot size must be positive")
        if self.right not in {"CE", "PE"}:
            raise IndexMarketError("listed contract right must be CE or PE")
        if not isfinite(self.strike) or self.strike <= 0 or not isfinite(self.tick_size) or self.tick_size <= 0:
            raise IndexMarketError("listed contract strike and tick must be finite and positive")
        if len(self.source_snapshot_sha256) != 64 or any(
                c not in "0123456789abcdef" for c in self.source_snapshot_sha256):
            raise IndexMarketError("listed contract needs a lowercase SHA-256 source snapshot")


@dataclass(frozen=True)
class OptionResolution:
    status: str
    contracts: tuple[ListedOptionContract, ...]
    reason: str


class IndexCatalogue:
    """Separate index forecast coverage from effective-dated option eligibility."""

    def __init__(self, indices: list[IndexRecord], optionable: list[OptionableIndexRecord],
                 listed_contracts: list[ListedOptionContract] | None = None):
        self.indices = tuple(indices)
        self.optionable = tuple(optionable)
        self.listed_contracts = tuple(listed_contracts or ())
        for records, key in ((self.indices, lambda r: (r.canonical_id, r.valid_from)),
                             (self.optionable, lambda r: (r.canonical_id, r.valid_from))):
            if len({key(row) for row in records}) != len(records):
                raise IndexMarketError("duplicate effective-dated catalogue record")
        for record in self.optionable:
            if not any(i.canonical_id == record.canonical_id for i in self.indices):
                raise IndexMarketError("optionable index must exist in forecast index catalogue")
        optionable_keys = {(r.canonical_id, r.underlying.upper(), r.exchange.upper())
                           for r in self.optionable}
        for contract in self.listed_contracts:
            option_key = (contract.canonical_id, contract.underlying.upper(), contract.exchange.upper())
            if option_key not in optionable_keys:
                raise IndexMarketError("listed contract does not match an effective optionability record")
        contract_keys = [(r.canonical_id, r.tradingsymbol, r.expiry, r.source_snapshot_sha256)
                         for r in self.listed_contracts]
        if len(set(contract_keys)) != len(contract_keys):
            raise IndexMarketError("duplicate listed option contract in source snapshot")
        self._validate_no_overlap(self.indices)
        self._validate_no_overlap(self.optionable)

    @staticmethod
    def _validate_no_overlap(records) -> None:
        by_id: dict[str, list] = {}
        for row in records:
            by_id.setdefault(row.canonical_id, []).append(row)
        for rows in by_id.values():
            rows.sort(key=lambda r: r.valid_from)
            for left, right in zip(rows, rows[1:]):
                if left.valid_to is None or left.valid_to >= right.valid_from:
                    raise IndexMarketError("effective-dated catalogue intervals overlap")

    def index_at(self, canonical_id: str, day: date) -> IndexRecord | None:
        return next((r for r in self.indices if r.canonical_id == canonical_id
                     and r.valid_from <= day and (r.valid_to is None or day <= r.valid_to)), None)

    def is_optionable_at(self, canonical_id: str, day: date) -> bool:
        return any(r.canonical_id == canonical_id and r.valid_from <= day
                   and (r.valid_to is None or day <= r.valid_to) for r in self.optionable)

    def resolve_options(self, canonical_id: str, day: date) -> OptionResolution:
        """Resolve only listed, unexpired contracts; absent/unsupported rows mean NO_OPTION_TRADE."""
        index = self.index_at(canonical_id, day)
        if index is None:
            return OptionResolution("NO_OPTION_TRADE", (), "index_not_effective")
        optionability = next((r for r in self.optionable if r.canonical_id == canonical_id
                              and r.valid_from <= day and (r.valid_to is None or day <= r.valid_to)), None)
        if optionability is None:
            return OptionResolution("NO_OPTION_TRADE", (), "underlying_not_optionable")
        contracts = tuple(sorted(
            (r for r in self.listed_contracts if r.canonical_id == canonical_id
             and r.underlying.upper() == optionability.underlying.upper()
             and r.exchange.upper() == optionability.exchange.upper() and r.expiry >= day
             and r.source_snapshot_sha256 == optionability.source_snapshot_sha256),
            key=lambda r: (r.expiry, r.strike, r.right, r.tradingsymbol)))
        if not contracts:
            return OptionResolution("NO_OPTION_TRADE", (), "no_currently_listed_contract_in_source_snapshot")
        return OptionResolution("CONTRACTS_AVAILABLE", contracts, "source_snapshot_listed_contracts")


@dataclass(frozen=True)
class IndexMinute:
    ts: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class IndexBar15m:
    start: datetime
    end: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    minute_count: int = 15
    source_type: str = "HISTORICAL_MINUTES"


@dataclass(frozen=True)
class IndexForwardTarget:
    """Point-in-time decision row with separate short, medium and session-close labels.

    ``label_end_*`` is retained for purging overlapping outcomes in chronological
    validation. Missing future bars stay ``None``; horizons are never carried across
    sessions or inferred from an incomplete session.
    """

    decision_at: datetime
    session_date: date
    return_15m: float | None
    label_end_15m: datetime | None
    return_30m: float | None
    label_end_30m: datetime | None
    return_60m: float | None
    label_end_60m: datetime | None
    return_close: float | None
    label_end_close: datetime | None


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise IndexMarketError("timestamps must be timezone-aware")
    return value.astimezone(IST)


def build_15m_bars(minutes: list[IndexMinute], *, as_of: datetime) -> list[IndexBar15m]:
    """Build only complete, exchange-aligned 15-minute bars available by the cutoff."""
    cutoff = _aware(as_of)
    by_time: dict[datetime, IndexMinute] = {}
    for row in minutes:
        ts, available = _aware(row.ts), _aware(row.available_at)
        if ts.second or ts.microsecond:  # minute precision is required
            raise IndexMarketError("minute timestamps must be aligned to whole minutes")
        if available < ts:
            raise IndexMarketError("observation cannot be available before its source timestamp")
        if not all(isfinite(float(v)) for v in (row.open, row.high, row.low, row.close)):
            raise IndexMarketError("OHLC must be finite")
        if (min(row.open, row.high, row.low, row.close) <= 0
                or row.high < max(row.open, row.close, row.low)
                or row.low > min(row.open, row.close, row.high)):
            raise IndexMarketError("invalid OHLC ordering")
        if ts.time() < SESSION_OPEN or ts.time() >= SESSION_CLOSE:
            continue
        if ts in by_time:
            raise IndexMarketError("duplicate index minute")
        by_time[ts] = row

    groups: dict[datetime, list[IndexMinute]] = {}
    for ts, row in by_time.items():
        session = datetime.combine(ts.date(), SESSION_OPEN, tzinfo=IST)
        offset = int((ts - session).total_seconds() // BAR.total_seconds())
        start = session + offset * BAR
        end = start + BAR
        if end.time() > SESSION_CLOSE:
            continue
        groups.setdefault(start, []).append(row)

    bars = []
    for start, rows in sorted(groups.items()):
        rows.sort(key=lambda r: _aware(r.ts))
        end = start + BAR
        expected = [start + timedelta(minutes=i) for i in range(15)]
        observed = [_aware(r.ts) for r in rows]
        available = max(_aware(r.available_at) for r in rows)
        if observed != expected or end > cutoff or available > cutoff:
            continue
        bars.append(IndexBar15m(start, end, available, rows[0].open,
                                max(r.high for r in rows), min(r.low for r in rows), rows[-1].close))
    return bars


def build_15m_bars_from_kite_ticks(ticks: Sequence[MarketEvent], *, instrument_id: str,
                                  as_of: datetime, maximum_gap: timedelta,
                                  calendar: VenueCalendar | None = None) -> list[IndexBar15m]:
    """Build complete, as-of index bars from Kite index ticks without equity fields.

    A bar is emitted only when every aligned minute bucket has an observed index tick,
    all tick availability clocks are within the requested cutoff, and both edge gaps
    plus every inter-tick gap are within the explicit ``maximum_gap`` (at most one
    minute). This is deliberately stricter than carrying prices across missing feed data.
    """
    cutoff = _aware(as_of)
    if not isinstance(instrument_id, str) or ":" not in instrument_id or not instrument_id.strip():
        raise IndexMarketError("an exchange-qualified index instrument_id is required")
    if (not isinstance(maximum_gap, timedelta) or maximum_gap <= timedelta(0)
            or maximum_gap > timedelta(minutes=1)):
        raise IndexMarketError("maximum_gap must be positive and no more than one minute")
    eligible: list[tuple[datetime, datetime, float, str, int | None]] = []
    bounds_by_day: dict[date, tuple[datetime, datetime]] = {}
    seen: dict[str, tuple[datetime, float]] = {}
    for event in ticks:
        if not isinstance(event, MarketEvent):
            raise IndexMarketError("index tick inputs must be normalized MarketEvent values")
        if event.instrument_id != instrument_id:
            raise IndexMarketError("index tick batch contains another instrument")
        if (event.kind is not EventKind.TICK or event.source != "KITE_CONNECT_READ_ONLY"
                or event.payload.get("schema") != "KITE_INDEX_TICK_V1"
                or not event.evidence_id):
            raise IndexMarketError("index tick does not have the normalized Kite index schema and packet evidence")
        try:
            price = float(event.payload["price"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise IndexMarketError("index tick price is missing or invalid") from exc
        if not isfinite(price) or price <= 0:
            raise IndexMarketError("index tick price must be positive and finite")
        observed = _aware(event.event_time)
        available = _aware(event.available_at)
        prior = seen.get(event.event_id)
        fingerprint = (observed, price)
        if prior is not None:
            if prior != fingerprint:
                raise IndexMarketError("duplicate index tick identity has conflicting data")
            continue
        seen[event.event_id] = fingerprint
        if observed > cutoff or available > cutoff:
            continue
        if available < observed:
            raise IndexMarketError("index tick cannot be available before its exchange observation")
        local = observed.astimezone(IST)
        if calendar is None:
            session_start = datetime.combine(local.date(), SESSION_OPEN, tzinfo=IST)
            session_end = datetime.combine(local.date(), SESSION_CLOSE, tzinfo=IST)
        else:
            venue = instrument_id.split(":", 1)[0].upper()
            try:
                if not calendar.is_session(venue, local.date()):
                    continue
                opens_utc, closes_utc = calendar.session_bounds_utc(venue, local.date())
            except CalendarError as exc:
                raise IndexMarketError(f"index event date is outside sourced calendar coverage: {exc}") from exc
            session_start, session_end = opens_utc.astimezone(IST), closes_utc.astimezone(IST)
            if any(value.second or value.microsecond for value in (session_start, session_end)):
                raise IndexMarketError("sourced index session boundaries must align to whole minutes")
            bounds_by_day[local.date()] = (session_start, session_end)
        if session_start <= local < session_end:
            eligible.append((local, available, price, event.event_id, event.sequence))

    grouped: dict[datetime, list[tuple[datetime, datetime, float, str, int | None]]] = {}
    for row in eligible:
        local = row[0]
        if calendar is None:
            session_start = datetime.combine(local.date(), SESSION_OPEN, tzinfo=IST)
        else:
            session_start = bounds_by_day[local.date()][0]
        bucket = int((local - session_start).total_seconds() // 60)
        start = session_start + (bucket // 15) * BAR
        grouped.setdefault(start, []).append(row)

    bars: list[IndexBar15m] = []
    for start, rows in sorted(grouped.items()):
        end = start + BAR
        session_end = (datetime.combine(start.date(), SESSION_CLOSE, tzinfo=IST)
                       if calendar is None else bounds_by_day[start.date()][1])
        if end > cutoff or end > session_end:
            continue
        rows.sort(key=lambda row: (row[0], row[4] if row[4] is not None else -1, row[3]))
        minute_buckets = {int((row[0] - start).total_seconds() // 60) for row in rows}
        if minute_buckets != set(range(15)):
            continue
        points = [start, *(row[0] for row in rows), end]
        if any(right - left > maximum_gap for left, right in zip(points, points[1:])):
            continue
        prices = [row[2] for row in rows]
        available = max(row[1] for row in rows)
        bars.append(IndexBar15m(start, end, available, prices[0], max(prices), min(prices), prices[-1],
                                minute_count=15, source_type="KITE_INDEX_TICKS"))
    return bars


class IndexTickBarAggregator:
    """Continuously assemble immutable index bars from drained Kite index events.

    Replayed events are idempotent, out-of-order batches are sorted by event time and
    source sequence, and a previously emitted bar is never revised by a late packet.
    Unemitted state is bounded so a stalled feed cannot grow memory without limit.
    """

    def __init__(self, *, instrument_id: str, maximum_gap: timedelta,
                 max_buffered_events: int = 50_000,
                 calendar: VenueCalendar | None = None) -> None:
        if not isinstance(instrument_id, str) or ":" not in instrument_id or not instrument_id.strip():
            raise IndexMarketError("an exchange-qualified index instrument_id is required")
        if (not isinstance(maximum_gap, timedelta) or maximum_gap <= timedelta(0)
                or maximum_gap > timedelta(minutes=1)):
            raise IndexMarketError("maximum_gap must be positive and no more than one minute")
        if type(max_buffered_events) is not int or max_buffered_events < 15:
            raise IndexMarketError("max_buffered_events must be an integer of at least 15")
        self.instrument_id = instrument_id
        self.maximum_gap = maximum_gap
        self.max_buffered_events = max_buffered_events
        self.calendar = calendar
        self._events: dict[str, MarketEvent] = {}
        self._last_as_of: datetime | None = None
        self._last_emitted_end: datetime | None = None
        self._late_events_rejected = 0

    @property
    def late_events_rejected(self) -> int:
        return self._late_events_rejected

    @property
    def as_of(self) -> datetime | None:
        return self._last_as_of

    def fork(self) -> IndexTickBarAggregator:
        """Copy in-memory state so a caller can commit work before swapping state."""
        duplicate = IndexTickBarAggregator(instrument_id=self.instrument_id,
                                           maximum_gap=self.maximum_gap,
                                           max_buffered_events=self.max_buffered_events,
                                           calendar=self.calendar)
        duplicate._events = dict(self._events)
        duplicate._last_as_of = self._last_as_of
        duplicate._last_emitted_end = self._last_emitted_end
        duplicate._late_events_rejected = self._late_events_rejected
        return duplicate

    @staticmethod
    def _event_order(event: MarketEvent) -> tuple[datetime, int, str]:
        return (_aware(event.event_time), event.sequence if event.sequence is not None else -1, event.event_id)

    def ingest(self, events: Sequence[MarketEvent], *, as_of: datetime) -> tuple[IndexTickBarEmission, ...]:
        """Append a batch and return only newly completed, source-bound bars."""
        cutoff = _aware(as_of)
        if self._last_as_of is not None and cutoff < self._last_as_of:
            raise IndexMarketError("index bar aggregation as-of clock cannot move backwards")
        candidate_events = dict(self._events)
        last_emitted_end = self._last_emitted_end
        late_rejected = 0
        for event in events:
            if not isinstance(event, MarketEvent) or event.instrument_id != self.instrument_id:
                raise IndexMarketError("index aggregator received a non-event or another instrument")
            if (event.kind is not EventKind.TICK or event.source != "KITE_CONNECT_READ_ONLY"
                    or event.payload.get("schema") != "KITE_INDEX_TICK_V1"
                    or not event.evidence_id):
                raise IndexMarketError("index tick does not have the normalized Kite index schema and packet evidence")
            if last_emitted_end is not None and _aware(event.event_time) < last_emitted_end:
                # Late source events cannot alter a published bar; retain an explicit count.
                late_rejected += 1
                continue
            prior = candidate_events.get(event.event_id)
            if prior is not None:
                if prior.as_dict() != event.as_dict():
                    raise IndexMarketError("duplicate index tick identity has conflicting data")
                continue
            candidate_events[event.event_id] = event
        if len(candidate_events) > self.max_buffered_events:
            raise IndexMarketError("index tick backlog exceeds the frozen in-memory bound")

        bars = build_15m_bars_from_kite_ticks(
            tuple(candidate_events.values()), instrument_id=self.instrument_id,
            as_of=cutoff, maximum_gap=self.maximum_gap, calendar=self.calendar,
        )
        emitted: list[IndexTickBarEmission] = []
        for bar in bars:
            if last_emitted_end is not None and bar.end <= last_emitted_end:
                continue
            start, end = _aware(bar.start), _aware(bar.end)
            source_events = sorted(
                (event for event in candidate_events.values()
                 if start <= _aware(event.event_time) < end and _aware(event.available_at) <= cutoff),
                key=self._event_order,
            )
            event_ids = tuple(event.event_id for event in source_events)
            evidence_hashes = tuple(event.evidence_id for event in source_events if event.evidence_id is not None)
            body = {
                "instrument_id": self.instrument_id,
                "bar": {"start": bar.start.isoformat(), "end": bar.end.isoformat(),
                        "available_at": bar.available_at.isoformat(), "open": bar.open,
                        "high": bar.high, "low": bar.low, "close": bar.close,
                        "source_type": bar.source_type},
                "source_event_ids": event_ids,
                "source_evidence_sha256": evidence_hashes,
                "emitted_at": cutoff.isoformat(),
            }
            encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
            digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            emitted.append(IndexTickBarEmission(self.instrument_id, bar, event_ids,
                                                evidence_hashes, cutoff, digest))
            last_emitted_end = end
        if last_emitted_end is not None:
            candidate_events = {event_id: event for event_id, event in candidate_events.items()
                                if _aware(event.event_time) >= last_emitted_end}
        self._events = candidate_events
        self._last_emitted_end = last_emitted_end
        self._last_as_of = cutoff
        self._late_events_rejected += late_rejected
        return tuple(emitted)


class DurableIndexTickBarAggregator:
    """SQLite-backed crash-recoverable wrapper for the Kite index bar aggregator.

    Each accepted batch and its deterministic emissions are stored in the shared
    append-only audit journal. Restart reconstructs state by replay and verifies
    every emission digest before exposing it. SQLite durability is local evidence,
    not an independently witnessed or tamper-proof archive.
    """

    def __init__(self, connection: sqlite3.Connection, *, session_id: str,
                 instrument_id: str, session_date: date, maximum_gap: timedelta,
                 max_buffered_events: int = 50_000,
                 calendar: VenueCalendar | None = None) -> None:
        if not session_id.strip():
            raise IndexMarketError("durable index aggregation requires a session_id")
        if not isinstance(session_date, date) or isinstance(session_date, datetime):
            raise IndexMarketError("session_date must be a calendar date")
        self.connection = connection
        self.session_id = session_id
        self.session_date = session_date
        self.calendar = calendar
        self._journal = DurableSessionJournal(connection)
        self._aggregator = IndexTickBarAggregator(
            instrument_id=instrument_id, maximum_gap=maximum_gap,
            max_buffered_events=max_buffered_events, calendar=calendar)
        self._emissions: list[IndexTickBarEmission] = []
        self._batch_ids: dict[str, str] = {}
        self._scope = {
            "session_id": session_id,
            "session_date": session_date.isoformat(),
            "instrument_id": instrument_id,
            "maximum_gap_microseconds": int(maximum_gap.total_seconds() * 1_000_000),
            "max_buffered_events": max_buffered_events,
            "calendar_sha256": calendar.sha256() if calendar is not None else None,
        }
        self._recover()

    @property
    def as_of(self) -> datetime | None:
        return self._aggregator.as_of

    @property
    def late_events_rejected(self) -> int:
        return self._aggregator.late_events_rejected

    def emissions(self) -> tuple[IndexTickBarEmission, ...]:
        """Return all committed emissions, including those recovered after restart."""
        return tuple(self._emissions)

    def _recover(self) -> None:
        try:
            rows = self._journal.audit_records(self.session_id)
            for row in rows:
                if row["kind"] != "kite_index_tick_batch":
                    continue
                record = row["record"]
                if record.get("scope") != self._scope:
                    raise IndexMarketError("durable index journal scope differs from requested session")
                batch_id = str(record["batch_id"])
                event_rows = record["events"]
                events = tuple(MarketEvent.from_dict(event) for event in event_rows)
                cutoff = datetime.fromisoformat(record["as_of"])
                if cutoff.date() != self.session_date or any(
                        event.event_time.astimezone(IST).date() != self.session_date
                        for event in events):
                    raise IndexMarketError("durable index batch contains data outside its frozen session date")
                actual_id = self._batch_identity(events, cutoff)
                if actual_id != batch_id:
                    raise IndexMarketError("durable index batch identity does not match its payload")
                candidate = self._aggregator.fork()
                emitted = candidate.ingest(events, as_of=cutoff)
                digests = [item.emission_sha256 for item in emitted]
                if digests != record.get("emission_sha256"):
                    raise IndexMarketError("durable index replay emission digest mismatch")
                self._aggregator = candidate
                self._emissions.extend(emitted)
                self._batch_ids[batch_id] = row["record_sha256"]
        except (DurableJournalError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, IndexMarketError):
                raise
            raise IndexMarketError(f"durable index journal recovery failed: {exc}") from exc

    @staticmethod
    def _batch_identity(events: Sequence[MarketEvent], cutoff: datetime) -> str:
        body = {"as_of": _aware(cutoff).isoformat(),
                "events": [event.as_dict() for event in events]}
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def process(self, events: Sequence[MarketEvent], *, as_of: datetime
                ) -> tuple[IndexTickBarEmission, ...]:
        """Commit a batch atomically; exact retry is idempotent and returns no new bars."""
        cutoff = _aware(as_of)
        if cutoff.date() != self.session_date or any(
                event.event_time.astimezone(IST).date() != self.session_date for event in events):
            raise IndexMarketError("durable index batch must stay within its frozen session date")
        event_rows = [event.as_dict() for event in events]
        batch_id = self._batch_identity(events, cutoff)
        record = {"scope": self._scope, "batch_id": batch_id,
                  "as_of": cutoff.isoformat(), "events": event_rows}
        if batch_id in self._batch_ids:
            return ()

        candidate = self._aggregator.fork()
        try:
            emitted = candidate.ingest(events, as_of=cutoff)
            record["emission_sha256"] = [item.emission_sha256 for item in emitted]
            self.connection.execute("BEGIN IMMEDIATE")
            self._journal.append_audit(
                session_id=self.session_id, kind="kite_index_tick_batch", record_id=batch_id,
                occurred_at=cutoff, record=record)
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        self._aggregator = candidate
        self._emissions.extend(emitted)
        _, record_digest = self._journal.canonical(record)
        self._batch_ids[batch_id] = record_digest
        return emitted


def forward_return(bars: list[IndexBar15m], index: int, *, horizon_bars: int = 1) -> float:
    """Return close-to-close target for an exact same-session horizon; never a feature."""
    if horizon_bars not in (1, 2, 4):
        raise IndexMarketError("supported horizons are 15m, 30m and 60m")
    target = index + horizon_bars
    if index < 0 or target >= len(bars):
        raise IndexMarketError("future target is not available")
    base, future = bars[index], bars[target]
    if future.end - base.end != horizon_bars * BAR or future.end.date() != base.end.date():
        raise IndexMarketError("target bars must be contiguous and within the same session")
    return future.close / base.close - 1.0


def forward_targets(bars: list[IndexBar15m]) -> list[IndexForwardTarget]:
    """Create 15m/30m/60m and same-session-close targets for each decision bar.

    Short-horizon targets require exact contiguous 15-minute bars. The close target is
    defined only when that same session has a complete bar ending at 15:30 IST and that
    bar is strictly after the decision. This keeps 15-minute claims separable from
    longer-horizon relevance and makes each outcome's end clock available for purging.
    """
    by_session: dict[date, list[tuple[int, IndexBar15m]]] = {}
    for index, bar in enumerate(bars):
        by_session.setdefault(bar.end.date(), []).append((index, bar))

    targets: list[IndexForwardTarget] = []
    for index, bar in enumerate(bars):
        values: dict[int, tuple[float | None, datetime | None]] = {}
        for horizon in (1, 2, 4):
            try:
                outcome = bars[index + horizon]
                value = forward_return(bars, index, horizon_bars=horizon)
                values[horizon] = (value, outcome.end)
            except (IndexError, IndexMarketError):
                values[horizon] = (None, None)

        close_target: tuple[float | None, datetime | None] = (None, None)
        session_bars = by_session[bar.end.date()]
        close_rows = [(i, candidate) for i, candidate in session_bars
                      if candidate.end.time() == SESSION_CLOSE]
        if close_rows:
            _, close_bar = close_rows[-1]
            if close_bar.end > bar.end:
                close_target = (close_bar.close / bar.close - 1.0, close_bar.end)

        targets.append(IndexForwardTarget(
            decision_at=bar.end, session_date=bar.end.date(),
            return_15m=values[1][0], label_end_15m=values[1][1],
            return_30m=values[2][0], label_end_30m=values[2][1],
            return_60m=values[4][0], label_end_60m=values[4][1],
            return_close=close_target[0], label_end_close=close_target[1]))
    return targets


def summarize_forward_distributions(
        targets: list[IndexForwardTarget]) -> dict[str, dict[str, float | int | None] | bool]:
    """Describe realized forward-return samples without treating them as independent.

    Adjacent decision rows have overlapping outcomes. The result is descriptive only;
    use dependence-aware inference and a frozen out-of-sample manifest for significance.
    Quantiles use linear interpolation between sorted observations.
    """
    fields = {"15m": "return_15m", "30m": "return_30m",
              "60m": "return_60m", "close": "return_close"}
    result: dict[str, dict[str, float | int | None] | bool] = {"descriptive_only": True}

    def quantile(values: list[float], probability: float) -> float | None:
        if not values:
            return None
        position = probability * (len(values) - 1)
        low = int(position)
        high = min(low + 1, len(values) - 1)
        weight = position - low
        return values[low] * (1.0 - weight) + values[high] * weight

    for horizon, field_name in fields.items():
        values = sorted(float(value) for row in targets
                        if (value := getattr(row, field_name)) is not None)
        count = len(values)

        mean = sum(values) / count if count else None
        stdev = ((sum((value - mean) ** 2 for value in values) / count) ** 0.5
                 if count and mean is not None else None)
        result[horizon] = {
            "n": count, "missing": len(targets) - count, "mean": mean, "stdev": stdev,
            "q05": quantile(values, 0.05), "q25": quantile(values, 0.25),
            "median": quantile(values, 0.50), "q75": quantile(values, 0.75),
            "q95": quantile(values, 0.95),
            "minimum": values[0] if values else None,
            "maximum": values[-1] if values else None,
        }
    return result


def direction_label(realized_return: float, *, noise_threshold: float) -> str:
    """Apply a frozen, positive training-period noise threshold to a realized target."""
    if not isfinite(realized_return) or not isfinite(noise_threshold) or noise_threshold <= 0:
        raise IndexMarketError("finite realized return and positive frozen noise threshold required")
    if realized_return > noise_threshold:
        return "UP"
    if realized_return < -noise_threshold:
        return "DOWN"
    return "FLAT"
