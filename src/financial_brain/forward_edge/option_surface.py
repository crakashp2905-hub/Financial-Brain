"""Quote-quality-gated, single-as-of implied-volatility surface snapshots.

This is a research diagnostic, not a live option recommendation. It refuses stale,
future, crossed, wide, mismatched, or no-arbitrage-inconsistent quote sets. The
implemented static checks cover European call bounds, strike monotonicity and
butterfly convexity; calendar-spread arbitrage is intentionally not inferred.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TypedDict, cast

from financial_brain.kernel.options import OptionError, greeks, implied_vol


class OptionSurfaceError(ValueError):
    """Invalid option snapshot, quote, or static arbitrage diagnostic."""


@dataclass(frozen=True, slots=True)
class OptionSurfaceQuote:
    quote_id: str
    source_id: str
    source_sha256: str
    underlying_id: str
    instrument_id: str
    expiry_at: datetime
    strike: float
    option_type: str
    observed_at: datetime
    available_at: datetime
    bid: float
    ask: float
    bid_quantity: int
    ask_quantity: int
    open_interest: int | None = None
    oi_observed_at: datetime | None = None
    oi_available_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OptionSurfaceRequest:
    underlying_id: str
    spot: float
    rate: float
    dividend_yield: float
    as_of: datetime
    max_quote_age_seconds: float
    max_spread_bps: float
    quotes: tuple[OptionSurfaceQuote, ...]


class _QuotePoint(TypedDict):
    call_mid: float
    iv: float
    greeks: dict[str, float]
    quote_id: str
    source_id: str
    source_sha256: str
    instrument_id: str
    observed_at: str
    available_at: str
    spread_bps: float


def _aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OptionSurfaceError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _wing_iv(points: dict[str, list[dict[str, float]]], side: str,
             target_delta: float) -> float | None:
    eligible = [point for point in points[side]
                if abs(abs(point["delta"]) - target_delta) <= 0.10]
    if not eligible:
        return None
    closest = min(eligible, key=lambda point: abs(abs(point["delta"]) - target_delta))
    return closest["iv"]


def build_option_surface(request: OptionSurfaceRequest) -> dict[str, object]:
    """Build immutable IV/Greek points from one decision-time, source-hashed snapshot."""
    if not isinstance(request, OptionSurfaceRequest) or not request.quotes:
        raise OptionSurfaceError("a typed request with option quotes is required")
    as_of = _aware_utc(request.as_of, "as_of")
    if not request.underlying_id.strip():
        raise OptionSurfaceError("underlying_id is required")
    if (not all(math.isfinite(x) for x in (request.spot, request.rate, request.dividend_yield,
                                            request.max_quote_age_seconds, request.max_spread_bps))
            or request.spot <= 0 or request.max_quote_age_seconds < 0 or request.max_spread_bps <= 0):
        raise OptionSurfaceError("spot, rate, yield and quote thresholds must be finite and valid")
    if len({quote.quote_id for quote in request.quotes}) != len(request.quotes):
        raise OptionSurfaceError("quote IDs must be unique in a snapshot")

    calls: dict[datetime, dict[float, dict[str, _QuotePoint]]] = {}
    oi_values: dict[datetime, dict[str, list[int]]] = {}
    excluded_quotes: list[dict[str, str]] = []
    for quote in request.quotes:
        expiry = _aware_utc(quote.expiry_at, "expiry_at")
        observed = _aware_utc(quote.observed_at, "observed_at")
        available = _aware_utc(quote.available_at, "available_at")
        if not all(isinstance(value, str) and value.strip() for value in
                   (quote.quote_id, quote.source_id, quote.underlying_id, quote.instrument_id)):
            raise OptionSurfaceError("quote identity and source are required")
        if (len(quote.source_sha256) != 64 or any(c not in "0123456789abcdef" for c in quote.source_sha256)):
            raise OptionSurfaceError("source_sha256 must be lowercase SHA-256")
        if quote.underlying_id != request.underlying_id:
            raise OptionSurfaceError("quote underlying differs from requested surface")
        if quote.option_type not in {"CE", "PE"} or not math.isfinite(quote.strike) or quote.strike <= 0:
            raise OptionSurfaceError("option type and positive finite strike are required")
        if expiry <= as_of or observed > as_of or available > as_of or available < observed:
            raise OptionSurfaceError("quote is expired, future-dated, or unavailable at snapshot time")
        age = (as_of - observed).total_seconds()
        if age > request.max_quote_age_seconds:
            raise OptionSurfaceError("option quote is stale")
        values = (quote.bid, quote.ask)
        if (not all(math.isfinite(x) for x in values) or quote.bid <= 0 or quote.ask < quote.bid
                or type(quote.bid_quantity) is not int or type(quote.ask_quantity) is not int
                or quote.bid_quantity <= 0 or quote.ask_quantity <= 0):
            raise OptionSurfaceError("positive, uncrossed bid/ask and displayed quantities are required")
        if quote.open_interest is not None:
            if (type(quote.open_interest) is not int or quote.open_interest < 0
                    or quote.oi_observed_at is None or quote.oi_available_at is None):
                raise OptionSurfaceError("open interest needs a non-negative integer and both timestamps")
            oi_observed = _aware_utc(quote.oi_observed_at, "oi_observed_at")
            oi_available = _aware_utc(quote.oi_available_at, "oi_available_at")
            if (oi_observed > as_of or oi_available > as_of or oi_available < oi_observed
                    or (as_of - oi_observed).total_seconds() > request.max_quote_age_seconds):
                raise OptionSurfaceError("open interest is future-dated, unavailable, or stale")
        mid = (quote.bid + quote.ask) / 2
        spread_bps = (quote.ask - quote.bid) / mid * 10_000
        if spread_bps > request.max_spread_bps:
            excluded_quotes.append({"quote_id": quote.quote_id, "reason": "SPREAD_EXCEEDS_POLICY"})
            continue
        t = (expiry - as_of).total_seconds() / (365.0 * 24 * 60 * 60)
        try:
            iv = implied_vol(mid, request.spot, quote.strike, t, request.rate,
                             quote.option_type == "CE", request.dividend_yield)
            point_greeks = greeks(request.spot, quote.strike, t, request.rate, iv,
                                  quote.option_type == "CE", request.dividend_yield)
            call_mid = (mid if quote.option_type == "CE" else
                        mid + request.spot * math.exp(-request.dividend_yield * t)
                        - quote.strike * math.exp(-request.rate * t))
        except (OptionError, ValueError, OverflowError) as exc:
            raise OptionSurfaceError(f"quote failed no-arbitrage/IV validation: {quote.quote_id}") from exc
        if not point_greeks or any(not math.isfinite(value) for value in point_greeks.values()):
            raise OptionSurfaceError(f"Greek values must be finite: {quote.quote_id}")
        if call_mid < -1e-9:
            raise OptionSurfaceError("put-call parity implies a negative call price")
        strike_rows = calls.setdefault(expiry, {})
        row = strike_rows.setdefault(quote.strike, {})
        if quote.option_type in row:
            raise OptionSurfaceError("duplicate option side for expiry and strike")
        row[quote.option_type] = {
            "call_mid": call_mid, "iv": iv, "greeks": point_greeks,
            "quote_id": quote.quote_id, "source_id": quote.source_id,
            "source_sha256": quote.source_sha256,
            "instrument_id": quote.instrument_id,
            "observed_at": observed.isoformat(), "available_at": available.isoformat(),
            "spread_bps": spread_bps,
        }
        oi_rows = oi_values.setdefault(expiry, {"CE": [], "PE": []})
        if quote.open_interest is not None:
            oi_rows[quote.option_type].append(quote.open_interest)

    points: list[dict[str, object]] = []
    diagnostics: list[dict[str, object]] = []
    expiry_summaries: list[dict[str, object]] = []
    for expiry in sorted(calls):
        strikes = calls[expiry]
        if len(strikes) < 3:
            raise OptionSurfaceError(
                "each expiry needs at least three clean distinct strikes after quote exclusions"
            )
        rows: list[tuple[float, float, _QuotePoint]] = []
        for strike in sorted(strikes):
            side_rows = strikes[strike]
            if "CE" in side_rows:
                chosen = side_rows["CE"]
                if "PE" in side_rows:
                    put = side_rows["PE"]
                    if abs(chosen["call_mid"] - put["call_mid"]) > (
                            (request.max_spread_bps / 10_000) * max(chosen["call_mid"], 1.0)):
                        raise OptionSurfaceError("call/put midpoint parity disagreement exceeds tolerance")
            elif "PE" in side_rows:
                chosen = side_rows["PE"]
            else:
                raise OptionSurfaceError("strike has no usable call or put quote")
            price = float(chosen["call_mid"])
            rows.append((strike, price, chosen))
        slopes = []
        for (k0, c0, _), (k1, c1, _) in zip(rows, rows[1:]):
            if c1 > c0 + 1e-8:
                raise OptionSurfaceError("call prices increase with strike (monotonicity violation)")
            slopes.append((c1 - c0) / (k1 - k0))
        if any(right < left - 1e-8 for left, right in zip(slopes, slopes[1:])):
            raise OptionSurfaceError("call prices are not convex across strike (butterfly violation)")
        diagnostics.append({"expiry_at": expiry.isoformat(), "strike_count": len(rows),
                            "call_monotonicity": "PASS", "butterfly_convexity": "PASS"})
        side_points: dict[str, list[dict[str, float]]] = {"CE": [], "PE": []}
        for strike, call_mid, _chosen in rows:
            side_rows = strikes[strike]
            for side, iv_source in side_rows.items():
                side_points[side].append({"strike": strike, "iv": float(iv_source["iv"]),
                                          "delta": float(iv_source["greeks"]["delta"])})
                points.append({"expiry_at": expiry.isoformat(), "strike": strike,
                               "option_type": side, "call_equivalent_mid": call_mid,
                               "implied_volatility": float(iv_source["iv"]),
                               "greeks": iv_source["greeks"], "source_quote_id": iv_source["quote_id"],
                               "source_id": iv_source["source_id"],
                               "source_sha256": iv_source["source_sha256"],
                               "instrument_id": iv_source["instrument_id"],
                               "observed_at": iv_source["observed_at"],
                               "available_at": iv_source["available_at"],
                               "spread_bps": iv_source["spread_bps"]})
        atm_strike = min(strikes, key=lambda value: abs(value - request.spot))
        atm_vols = [float(side_rows["iv"]) for side_rows in strikes[atm_strike].values()]
        atm_iv = sum(atm_vols) / len(atm_vols)
        call_25d = _wing_iv(side_points, "CE", 0.25)
        put_25d = _wing_iv(side_points, "PE", 0.25)
        oi_side = oi_values.get(expiry, {"CE": [], "PE": []})
        expected_oi = sum(1 for strike_rows in strikes.values() for side in strike_rows)
        oi_count = len(oi_side["CE"]) + len(oi_side["PE"])
        oi_status = "COMPLETE" if oi_count == expected_oi and bool(oi_count) else (
            "MISSING" if not oi_count else "PARTIAL")
        call_oi = sum(oi_side["CE"]) if oi_status == "COMPLETE" else None
        put_oi = sum(oi_side["PE"]) if oi_status == "COMPLETE" else None
        expiry_summaries.append({
            "expiry_at": expiry.isoformat(), "atm_strike": atm_strike, "atm_iv": atm_iv,
            "call_25d_iv": call_25d, "put_25d_iv": put_25d,
            "risk_reversal_25d": call_25d - put_25d if call_25d is not None and put_25d is not None else None,
            "skew_status": "SUPPORTED" if call_25d is not None and put_25d is not None else "INSUFFICIENT_DELTA_COVERAGE",
            "open_interest_status": oi_status, "call_open_interest": call_oi,
            "put_open_interest": put_oi,
            "put_call_oi_ratio": (put_oi / call_oi if isinstance(call_oi, int) and call_oi > 0
                                   and isinstance(put_oi, int) else None),
        })

    term_structure = []
    for previous, current in zip(expiry_summaries, expiry_summaries[1:]):
        term_structure.append({"from_expiry": previous["expiry_at"], "to_expiry": current["expiry_at"],
                               "atm_iv_change": cast(float, current["atm_iv"])
                               - cast(float, previous["atm_iv"])})

    body: dict[str, object] = {
        "schema": "fb.option-iv-surface.v2", "underlying_id": request.underlying_id,
        "spot": request.spot, "rate": request.rate, "dividend_yield": request.dividend_yield,
        "as_of": as_of.isoformat(), "quality_gate": "PASS",
        "coverage_status": "DEGRADED" if excluded_quotes else "COMPLETE",
        "excluded_quotes": sorted(excluded_quotes, key=lambda row: row["quote_id"]),
        "arbitrage_checks": diagnostics,
        "calendar_spread_arbitrage": "NOT_TESTED",
        "points": points, "expiry_summaries": expiry_summaries,
        "term_structure": term_structure,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    body["snapshot_sha256"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return body
