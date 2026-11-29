"""C05 - Indian transaction cost model.

A backtest without these numbers is fiction. Indian round-trip friction is a large
multiple of a US equivalent, and it is *asymmetric*: STT on delivery is charged on both
legs, which is what kills high-turnover factor strategies that look excellent on paper.

Rates below are defaults as configured, not constants of nature - they are revised in
budgets and circulars. Override them via ``CostModel(...)`` and record which schedule a
backtest used. Impact cost is an estimate keyed to the liquidity bucket from
``universe.snapshot.liquidity_buckets``; it is the single largest and least certain term
outside the top few hundred names.

Everything is expressed as a fraction of turnover unless named ``_flat``.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from enum import Enum
from math import isfinite
from types import MappingProxyType


class Segment(str, Enum):
    DELIVERY = "delivery"     # equity delivery (CNC)
    INTRADAY = "intraday"     # equity intraday (MIS)
    FUT = "futures"
    OPT = "options"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


# Impact cost by liquidity bucket, one-way, as a fraction of notional.
# Deliberately pessimistic outside the mega/large buckets - see FEASIBILITY-INDIA.md.
DEFAULT_IMPACT = {
    "mega": 0.0005,    # top 100 by turnover
    "large": 0.0010,   # 101-300
    "mid": 0.0025,     # 301-750
    "small": 0.0060,   # 751-1500
    "micro": 0.0150,   # beyond
}


@dataclass(frozen=True)
class CostModel:
    """Indian cash and F&O cost schedule."""

    # Securities Transaction Tax
    stt_delivery: float = 0.001       # both legs
    stt_intraday_sell: float = 0.00025
    stt_futures_sell: float = 0.0005
    stt_options_sell: float = 0.0015   # on premium; current from 2026-04-01

    # Exchange transaction charges
    exch_txn_equity: float = 0.0000307
    exch_txn_futures: float = 0.0000183
    exch_txn_options: float = 0.0003553   # on premium

    # Statutory
    sebi_turnover: float = 0.000001
    stamp_buy_delivery: float = 0.00015      # 0.015% of a delivery buy (Indian Stamp Act, uniform since July 2020)
    stamp_buy_intraday: float = 0.00003      # 0.003% of an intraday buy
    stamp_buy_futures: float = 0.00002       # 0.002% of a futures buy
    stamp_buy_options: float = 0.00003       # 0.003% of an options buy
    gst_rate: float = 0.18                # on brokerage + exchange + SEBI charges

    # Depository charge: a flat fee per stock per day on the SELL of a delivery position (CDSL fee + the
    # participant's fee + GST, about Rs 15.34 at a discount broker). It is per scrip, not per rupee, so it
    # is invisible on a large order and 15 bp on a Rs 10,000 one.
    dp_charge_flat: float = 15.34

    # Broker
    brokerage_rate: float = 0.0003        # discount brokers: 0 on delivery, 0.03% intraday
    brokerage_cap_flat: float = 20.0
    brokerage_delivery_flat: float = 0.0
    brokerage_options_flat: float = 20.0

    impact: dict = field(default_factory=lambda: dict(DEFAULT_IMPACT))

    def __post_init__(self) -> None:
        rate_fields = (
            "stt_delivery", "stt_intraday_sell", "stt_futures_sell", "stt_options_sell",
            "exch_txn_equity", "exch_txn_futures", "exch_txn_options", "sebi_turnover",
            "stamp_buy_delivery", "stamp_buy_intraday", "stamp_buy_futures", "stamp_buy_options",
            "gst_rate", "brokerage_rate",
        )
        for name in rate_fields:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be a finite rate between zero and one")
        for name in ("dp_charge_flat", "brokerage_cap_flat", "brokerage_delivery_flat",
                     "brokerage_options_flat"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite non-negative amount")
        if not isinstance(self.impact, dict) or not self.impact:
            raise ValueError("impact must be a non-empty bucket-to-rate mapping")
        normalized: dict[str, float] = {}
        for bucket, value in self.impact.items():
            if not isinstance(bucket, str) or not bucket.strip() or isinstance(value, bool) \
                    or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
                raise ValueError("impact rates must have non-empty buckets and finite non-negative values")
            normalized[bucket] = float(value)
        if "mid" not in normalized:
            raise ValueError("impact schedule must define the mid fallback bucket")
        object.__setattr__(self, "impact", MappingProxyType(normalized))

    # ------------------------------------------------------------------ core
    def one_way(self, *, turnover: float, side: Side, segment: Segment = Segment.DELIVERY,
                bucket: str = "large", include_impact: bool = True) -> dict:
        """Cost of a single leg. Returns every component, not just a total.

        Components are itemised deliberately: when a strategy dies on costs you need to
        know *which* cost killed it, because the remedies differ (lower turnover vs
        larger caps vs different segment).
        """
        turnover = abs(float(turnover))
        sell = side == Side.SELL

        # STT
        if segment == Segment.DELIVERY:
            stt = turnover * self.stt_delivery
        elif segment == Segment.INTRADAY:
            stt = turnover * self.stt_intraday_sell if sell else 0.0
        elif segment == Segment.FUT:
            stt = turnover * self.stt_futures_sell if sell else 0.0
        else:
            stt = turnover * self.stt_options_sell if sell else 0.0

        # Exchange
        if segment in (Segment.DELIVERY, Segment.INTRADAY):
            exch = turnover * self.exch_txn_equity
        elif segment == Segment.FUT:
            exch = turnover * self.exch_txn_futures
        else:
            exch = turnover * self.exch_txn_options

        sebi = turnover * self.sebi_turnover

        # Stamp duty - buy side only
        if sell:
            stamp = 0.0
        elif segment == Segment.DELIVERY:
            stamp = turnover * self.stamp_buy_delivery
        elif segment == Segment.INTRADAY:
            stamp = turnover * self.stamp_buy_intraday
        elif segment == Segment.FUT:
            stamp = turnover * self.stamp_buy_futures
        else:
            stamp = turnover * self.stamp_buy_options

        # Brokerage
        if segment == Segment.DELIVERY:
            brokerage = self.brokerage_delivery_flat
        elif segment == Segment.OPT:
            brokerage = self.brokerage_options_flat
        else:
            brokerage = min(turnover * self.brokerage_rate, self.brokerage_cap_flat)

        gst = (brokerage + exch + sebi) * self.gst_rate
        dp = self.dp_charge_flat if (sell and segment == Segment.DELIVERY) else 0.0
        impact = turnover * self.impact.get(bucket, self.impact["mid"]) if include_impact else 0.0

        total = stt + exch + sebi + stamp + brokerage + gst + dp + impact
        return {
            "turnover": turnover, "side": side.value, "segment": segment.value,
            "bucket": bucket, "stt": stt, "exchange": exch, "sebi": sebi, "stamp": stamp,
            "brokerage": brokerage, "gst": gst, "dp": dp, "impact": impact,
            "total": total, "bps": (total / turnover * 10_000) if turnover else 0.0,
        }

    def round_trip(self, *, turnover: float, segment: Segment = Segment.DELIVERY,
                   bucket: str = "large", include_impact: bool = True) -> dict:
        """Buy then sell the same notional. This is the number that kills strategies."""
        buy = self.one_way(turnover=turnover, side=Side.BUY, segment=segment,
                           bucket=bucket, include_impact=include_impact)
        sell = self.one_way(turnover=turnover, side=Side.SELL, segment=segment,
                            bucket=bucket, include_impact=include_impact)
        total = buy["total"] + sell["total"]
        return {
            "buy": buy, "sell": sell, "total": total,
            "bps": (total / turnover * 10_000) if turnover else 0.0,
        }

    # ------------------------------------------------------- strategy screens
    def breakeven_move(self, *, segment: Segment = Segment.DELIVERY,
                       bucket: str = "large") -> float:
        """Fractional price move needed just to cover one round trip."""
        return self.round_trip(turnover=1_000_000, segment=segment, bucket=bucket)["bps"] / 10_000

    def annual_drag(self, *, turnover_per_year: float,
                    segment: Segment = Segment.DELIVERY, bucket: str = "large") -> float:
        """Annual return drag for a strategy turning the portfolio over N times a year.

        ``turnover_per_year`` of 12 means the whole book is replaced monthly. Feeding this
        into the India Implementability Gate (C19) is how a hypothesis gets rejected
        *before* anyone wastes a backtest on it.
        """
        return turnover_per_year * self.round_trip(
            turnover=1_000_000, segment=segment, bucket=bucket)["bps"] / 10_000

    # --------------------------------------------------------------- impact law
    @staticmethod
    def sqrt_impact(*, order_value: float, adv_value: float, daily_vol: float,
                    y: float = 1.0) -> float:
        """One-way market impact of a metaorder, as a fraction of price, by the
        square-root law (Almgren et al. 2005; Toth et al. 2011; Bouchaud et al.):

            impact = Y * sigma_daily * sqrt(Q / V)

        Q is the order's traded value, V the name's average daily traded value, sigma its
        daily volatility. Y ~ 0.5-1 across markets; 1.0 is the conservative default. It
        grows with *size relative to liquidity*, which the bucket table cannot express -
        so capacity questions ("what happens at Rs 50 crore?") must use this.
        """
        if adv_value <= 0 or order_value <= 0:
            return 0.0 if order_value <= 0 else float("inf")
        return y * daily_vol * (order_value / adv_value) ** 0.5

    def round_trip_sized(self, *, order_value: float, adv_value: float, daily_vol: float,
                         y: float = 1.0, segment: Segment = Segment.DELIVERY) -> dict:
        """Round trip of a real order: statutory + broker costs on its notional plus
        square-root impact on each leg (replacing the bucket estimate)."""
        base = self.round_trip(turnover=order_value, segment=segment, include_impact=False)
        imp = 2 * self.sqrt_impact(order_value=order_value, adv_value=adv_value,
                                   daily_vol=daily_vol, y=y)
        frac = base["total"] / order_value + imp
        return {"fees": base["total"] / order_value, "impact": imp, "total": frac,
                "bps": frac * 10_000}

    def as_dict(self) -> dict:
        """Serialise the schedule so a backtest can record which costs it assumed."""
        return {item.name: (dict(self.impact) if item.name == "impact" else getattr(self, item.name))
                for item in fields(self)}


DEFAULT = CostModel()
