"""Point-in-time executable depth curves for exact listed option contracts.

This module consumes an already captured depth snapshot. It does not fetch data or infer
hidden liquidity. Each result is specific to one underlying, expiry, strike, right and
instrument identifier, with quote freshness and source provenance carried through.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import cast


class OptionDepthError(ValueError):
    """Invalid, stale, mismatched, or non-executable option depth evidence."""


@dataclass(frozen=True, slots=True)
class OptionDepthLevel:
    price: float
    quantity: int


@dataclass(frozen=True, slots=True)
class OptionDepthSnapshot:
    snapshot_id: str
    source_id: str
    source_sha256: str
    underlying_id: str
    instrument_id: str
    expiry_at: datetime
    strike: float
    option_type: str
    observed_at: datetime
    available_at: datetime
    bids: tuple[OptionDepthLevel, ...]
    asks: tuple[OptionDepthLevel, ...]


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise OptionDepthError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _side(levels: tuple[OptionDepthLevel, ...], *, buy: bool) -> list[OptionDepthLevel]:
    if not levels:
        raise OptionDepthError("both bid and ask depth are required")
    if any(not math.isfinite(level.price) or level.price <= 0
           or type(level.quantity) is not int or level.quantity <= 0 for level in levels):
        raise OptionDepthError("depth levels need positive finite prices and integer quantities")
    if len({level.price for level in levels}) != len(levels):
        raise OptionDepthError("duplicate prices within a depth side are not allowed")
    return sorted(levels, key=lambda level: level.price, reverse=not buy)


def build_option_depth_curve(*, snapshot: OptionDepthSnapshot, as_of: datetime,
                             max_quote_age_seconds: float,
                             quantities: tuple[int, ...]) -> dict[str, object]:
    """Return cumulative spread and executable VWAP for exact-contract requested sizes.

    Buy VWAP walks asks from best to worst; sell VWAP walks bids from best to worst.
    A requested size beyond displayed depth is marked unavailable, never extrapolated.
    """
    if not isinstance(snapshot, OptionDepthSnapshot):
        raise OptionDepthError("an exact-contract option depth snapshot is required")
    now = _utc(as_of, "as_of")
    observed = _utc(snapshot.observed_at, "observed_at")
    available = _utc(snapshot.available_at, "available_at")
    expiry = _utc(snapshot.expiry_at, "expiry_at")
    identity = (snapshot.snapshot_id, snapshot.source_id, snapshot.underlying_id,
                snapshot.instrument_id)
    if any(not isinstance(value, str) or not value.strip() for value in identity):
        raise OptionDepthError("snapshot, source, underlying and instrument identities are required")
    if (len(snapshot.source_sha256) != 64
            or any(char not in "0123456789abcdef" for char in snapshot.source_sha256)):
        raise OptionDepthError("source_sha256 must be lowercase SHA-256")
    if (not math.isfinite(snapshot.strike) or snapshot.strike <= 0
            or snapshot.option_type not in {"CE", "PE"}):
        raise OptionDepthError("positive strike and CE/PE contract right are required")
    if expiry <= now or observed > now or available > now or available < observed:
        raise OptionDepthError("depth is expired, future-dated, or unavailable at decision time")
    if (not math.isfinite(max_quote_age_seconds) or max_quote_age_seconds < 0
            or (now - observed).total_seconds() > max_quote_age_seconds):
        raise OptionDepthError("option depth quote is stale")
    if (not quantities or any(type(quantity) is not int or quantity <= 0 for quantity in quantities)
            or len(set(quantities)) != len(quantities)):
        raise OptionDepthError("requested quantities must be distinct positive integers")

    bids = _side(snapshot.bids, buy=False)
    asks = _side(snapshot.asks, buy=True)
    if bids[0].price >= asks[0].price:
        raise OptionDepthError("best bid must be below best ask")

    def walk(levels: list[OptionDepthLevel], quantity: int) -> dict[str, object]:
        remaining = quantity
        notional = 0.0
        fills: list[dict[str, int | float]] = []
        for level in levels:
            used = min(remaining, level.quantity)
            if used:
                fills.append({"price": level.price, "quantity": used})
                notional += level.price * used
                remaining -= used
            if remaining == 0:
                break
        return {"available": remaining == 0,
                "filled_quantity": quantity - remaining,
                "unfilled_quantity": remaining,
                "vwap": notional / quantity if remaining == 0 else None,
                "levels": fills}

    curve = []
    for quantity in sorted(quantities):
        buy = walk(asks, quantity)
        sell = walk(bids, quantity)
        buy_vwap, sell_vwap = buy["vwap"], sell["vwap"]
        buy_value = cast(float, buy_vwap) if buy_vwap is not None else None
        sell_value = cast(float, sell_vwap) if sell_vwap is not None else None
        curve.append({"quantity": quantity, "buy": buy, "sell": sell,
                      "round_trip_spread": (buy_value - sell_value
                                            if buy_value is not None and sell_value is not None else None),
                      "round_trip_spread_bps": (
                          (buy_value - sell_value)
                          / ((buy_value + sell_value) / 2) * 10_000
                          if buy_value is not None and sell_value is not None else None)})

    body: dict[str, object] = {
        "schema": "fb.option-depth-curve.v1",
        "contract": {"underlying_id": snapshot.underlying_id,
                     "instrument_id": snapshot.instrument_id,
                     "expiry_at": expiry.isoformat(), "strike": snapshot.strike,
                     "option_type": snapshot.option_type},
        "snapshot_id": snapshot.snapshot_id, "source_id": snapshot.source_id,
        "source_sha256": snapshot.source_sha256,
        "observed_at": observed.isoformat(), "available_at": available.isoformat(),
        "as_of": now.isoformat(),
        "quote_age_seconds": (now - observed).total_seconds(),
        "max_quote_age_seconds": max_quote_age_seconds,
        "top_of_book_spread": asks[0].price - bids[0].price,
        "top_of_book_spread_bps": (asks[0].price - bids[0].price)
        / ((asks[0].price + bids[0].price) / 2) * 10_000,
        "displayed_bid_quantity": sum(level.quantity for level in bids),
        "displayed_ask_quantity": sum(level.quantity for level in asks),
        "curve": curve,
        "limitations": ["DISPLAYED_DEPTH_ONLY", "NO_HIDDEN_LIQUIDITY_INFERENCE",
                        "NO_FILL_PROBABILITY_INFERENCE"],
    }
    body["snapshot_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return body
