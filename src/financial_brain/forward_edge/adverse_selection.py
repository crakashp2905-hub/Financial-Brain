"""Observed post-fill adverse-selection markouts with empirical uncertainty ranges.

The report is descriptive of supplied fills and later quote events. It is not a causal
fill model, and it makes no estimate for horizons without enough matched observations.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

from financial_brain.forward_edge.market_events import EventKind
from financial_brain.forward_edge.quote_archive import QuoteArchive


class AdverseSelectionError(ValueError):
    """Invalid or insufficient fill/quote evidence for markout estimation."""


@dataclass(frozen=True, slots=True)
class ObservedFill:
    fill_id: str
    instrument_id: str
    side: str
    quantity: int
    price: float
    filled_at: datetime
    source: str
    evidence_id: str


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    # Nearest-rank quantile, deterministic and distribution-free.
    return ordered[max(0, math.ceil(probability * len(ordered)) - 1)]


def estimate_adverse_selection(*, archive: QuoteArchive, fills: tuple[ObservedFill, ...],
                               instrument_id: str, session_date: date,
                               horizons: tuple[timedelta, ...], as_of: datetime,
                               max_quote_age: timedelta,
                               minimum_observations: int = 20) -> dict[str, object]:
    """Estimate signed post-fill midpoint markouts from later observed quote events.

    Positive bps means the midpoint moved adversely relative to the fill side. For each
    fill/horizon, the first eligible quote at or after the target horizon is selected.
    The supplied archive is searched only for the exact instrument and session.
    """
    if (not instrument_id.strip() or not fills or not horizons
            or len(set(horizons)) != len(horizons)
            or any(not isinstance(horizon, timedelta) or horizon <= timedelta(0) for horizon in horizons)
            or not isinstance(max_quote_age, timedelta) or max_quote_age <= timedelta(0)
            or type(minimum_observations) is not int or minimum_observations < 2
            or as_of.tzinfo is None or as_of.utcoffset() is None):
        raise AdverseSelectionError("instrument, fills, positive horizons, as_of and valid policies are required")
    if len({fill.fill_id for fill in fills}) != len(fills):
        raise AdverseSelectionError("fill IDs must be unique")
    for fill in fills:
        if (fill.instrument_id != instrument_id or fill.side not in {"BUY", "SELL"}
                or type(fill.quantity) is not int or fill.quantity <= 0
                or not math.isfinite(fill.price) or fill.price <= 0
                or fill.filled_at.tzinfo is None or fill.filled_at.utcoffset() is None
                or fill.filled_at > as_of
                or not fill.fill_id.strip() or not fill.source.strip() or not fill.evidence_id.strip()):
            raise AdverseSelectionError("fill identity, instrument, clocks, side and evidence must be valid")
    quotes = [event for event in archive.events_for_session(session_date, venue="NSE")
              if event.instrument_id == instrument_id and event.kind is EventKind.QUOTE
              and event.available_at <= as_of]
    matched: dict[timedelta, list[tuple[float, str, str, str]]] = {h: [] for h in horizons}
    for fill in fills:
        for horizon in horizons:
            target = fill.filled_at + horizon
            candidates = sorted((event for event in quotes if event.event_time >= target
                                 and event.event_time <= as_of
                                 and event.available_at >= fill.filled_at),
                                key=lambda event: (event.event_time, event.available_at, event.event_id))
            for quote in candidates:
                try:
                    bid, ask = float(quote.payload["bid"]), float(quote.payload["ask"])
                except (KeyError, TypeError, ValueError):
                    continue
                if (not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid
                        or (quote.event_time - target) > max_quote_age):
                    continue
                midpoint = (bid + ask) / 2
                signed = 1.0 if fill.side == "BUY" else -1.0
                adverse_bps = signed * (fill.price - midpoint) / fill.price * 10_000
                matched[horizon].append((adverse_bps, fill.fill_id, quote.sha256(), quote.source))
                break
    output = []
    for horizon in sorted(horizons):
        rows = matched[horizon]
        if len(rows) < minimum_observations:
            output.append({"horizon_seconds": horizon.total_seconds(), "observations": len(rows),
                           "estimate_available": False, "reason": "INSUFFICIENT_MATCHED_OBSERVATIONS",
                           "uncertainty_method": "NOT_ESTIMATED"})
            continue
        values = [row[0] for row in rows]
        sources = sorted({row[3] for row in rows})
        fill_ids = sorted(row[1] for row in rows)
        quote_hashes = sorted(row[2] for row in rows)
        output.append({"horizon_seconds": horizon.total_seconds(), "observations": len(rows),
                       "estimate_available": True,
                       "median_adverse_selection_bps": median(values),
                       "empirical_p10_p90_bps": [_quantile(values, .10), _quantile(values, .90)],
                       "empirical_p05_p95_bps": [_quantile(values, .05), _quantile(values, .95)],
                       "uncertainty_method": "EMPIRICAL_MARKOUT_DISPERSION_NEAREST_RANK",
                       "calibrated": all(s.lower().startswith(("kite:", "broker:", "exchange:"))
                                          for s in sources),
                       "source_classes": sources, "fill_ids_sha256": hashlib.sha256(
                           json.dumps(fill_ids, separators=(",", ":")).encode()).hexdigest(),
                       "quote_event_hashes": quote_hashes})
    body: dict[str, object] = {"schema": "fb.adverse-selection-markout.v1",
                               "instrument_id": instrument_id, "session_date": session_date.isoformat(),
                               "as_of": as_of.isoformat(), "max_quote_age_seconds": max_quote_age.total_seconds(),
                               "reports": output,
                               "limitations": ["OBSERVED_MATCHED_FILLS_ONLY", "EMPIRICAL_DISPERSION_NOT_CAUSAL",
                                               "NO_ESTIMATE_WHEN_MATCH_COVERAGE_IS_INSUFFICIENT"]}
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
