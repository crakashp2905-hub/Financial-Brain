"""The intraday paper-trading engine: fixed rules, fed prices, producing paper trades. No orders exist here.

One :class:`DayEngine` per trading day. It is fed the opening range at 09:30 and then a stream of prices; it
opens and closes **paper** trades by rules fixed in advance and versioned (:data:`VERSION`), charges the full
intraday cost schedule, and keeps every trade - winners, losers and the ones it skipped and why. It does not
know whether it is being fed live Kite quotes or a replay of minute candles; the runner decides that and
labels the result.

## Strategies in version ``live-v1`` (pre-registered in ``PRE-REGISTERED live paper trading v1``)

    ORB   opening-range breakout, long and short. Range = 09:15-09:29. From 09:30 to 11:00 the first price
          beyond the range opens a trade in its direction. Stop: the opposite end of the range. Target: 2R.
          Time exit 15:15. The backtest of exactly this (251,000 trades) lost 15-21 bp a trade after costs.
    GAP   gap fade. At 09:30, if the open is >= 1.5% above the previous close and the price is back below the
          open, short; mirror image for a gap down. Stop: the day's extreme so far. Target: the previous close.
          Time exit 15:15. Not backtested - this is its first test.

## Sizing (the plan's intraday rules)

Risk ``RISK_PER_TRADE`` of the paper account to the stop: quantity = risk / (entry - stop distance), capped at
``MAX_WEIGHT`` of the account per trade, and no new trade once open intraday exposure reaches ``MAX_GROSS`` x the
account (intraday margin). One trade per strategy per symbol per day.

The price that fills an entry or exit is the price the engine was given, so a feed sampled every 20 seconds
fills at the sampled price, not the exact trigger: stops are realistically *worse* than the trigger.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Callable

from ..costs.india import CostModel, Segment

VERSION = "live-v1"
ACCOUNT_INR = 1_000_000.0
RISK_PER_TRADE = 0.0025
MAX_WEIGHT = 0.10
MAX_GROSS = 5.0
OR_END = time(9, 30)
TRIGGER_END = time(11, 0)
TIME_EXIT = time(15, 15)
TARGET_R = 2.0
GAP_MIN = 0.015
# Only open a setup whose stated target pays for its estimated round-trip
# charges and spread. This is an entry filter, not a promise of realised profit.
MIN_REWARD_COST_RATIO = 1.0
STRATEGIES = ("ORB", "GAP")


class EngineError(ValueError):
    pass


@dataclass(frozen=True)
class StrategyRule:
    """Paper-only adapter for a decision-time intraday algorithm.

    ``signal`` receives the symbol state, latest price, clock and the latest
    observed market context. It returns ``(side, stop)`` or
    ``(side, stop, target)``; no future bars or broker handle are supplied.
    """

    signal: Callable[[SymbolDay, float, time, dict], tuple | None]
    requires: tuple[str, ...] = ()
    version: str = "unversioned"


@dataclass
class SymbolDay:
    symbol: str
    prev_close: float
    bucket: str = "large"
    open: float | None = None
    or_hi: float | None = None
    or_lo: float | None = None
    day_hi: float | None = None
    day_lo: float | None = None
    done: set = field(default_factory=set)        # strategies already traded today


@dataclass
class Trade:
    trade_id: str
    day: str
    strategy: str
    symbol: str
    side: str
    qty: int
    entry_ts: str
    entry_px: float
    stop: float
    target: float
    version: str = VERSION
    exit_ts: str | None = None
    exit_px: float | None = None
    exit_reason: str | None = None
    gross_pnl: float = 0.0
    costs: float = 0.0
    net_pnl: float = 0.0
    r_multiple: float = 0.0
    bucket: str = "large"
    entry_decision_px: float | None = None      #: the last price that triggered the entry
    exit_decision_px: float | None = None       #: the last price that triggered the exit
    spread_bp: float | None = None              #: quoted bid-ask spread at entry, bp of the mid
    shortfall_bp: float = 0.0                   #: implementation shortfall, both legs, bp of notional (positive hurts)
    # decision-time context, recorded for the loss review; none of it changes a live-v1 decision
    mkt_ret: float | None = None                #: equal-weighted return of the day's names, open to entry
    daily_up: bool | None = None                #: market above its 20-session average at the previous close
    gap: float | None = None                    #: this name's open against its previous close
    or_width: float | None = None               #: opening range, high minus low, over the open
    entry_minute: int | None = None             #: minutes after midnight IST
    # execution intelligence, recorded beside the fills; none of it changes a fill
    entry_vwap: float | None = None             #: the day's VWAP when the entry filled
    exit_vwap: float | None = None              #: the day's VWAP when the exit filled
    entry_walk_bp: float | None = None          #: extra cost had the order walked the visible book, bp of the touch
    entry_price_basis: str | None = None        #: observed two-sided quote or explicitly research-only estimate
    exit_price_basis: str | None = None         #: observed two-sided quote or explicitly research-only estimate

    @property
    def is_open(self) -> bool:
        return self.exit_ts is None

    @property
    def risk_inr(self) -> float:
        return abs(self.entry_px - self.stop) * self.qty


class DayEngine:
    def __init__(self, day: str, *, account: float = ACCOUNT_INR, risk: float = RISK_PER_TRADE,
                 costs: CostModel | None = None, strategies=STRATEGIES, half_spread: dict | None = None,
                 rules: dict[str, StrategyRule] | None = None,
                 require_observed_quote: bool = False, max_daily_loss_inr: float | None = None,
                 max_drawdown_inr: float | None = None):
        self.day = day
        self.account = account
        self.risk = risk
        self.costs = costs or CostModel()
        self.strategies = tuple(strategies)
        self.rules = dict(rules or {})
        self.require_observed_quote = require_observed_quote
        for name, value in (("max_daily_loss_inr", max_daily_loss_inr),
                            ("max_drawdown_inr", max_drawdown_inr)):
            if value is not None and (not isinstance(value, (int, float)) or value <= 0
                                      or not float(value) < float("inf")):
                raise EngineError(f"{name} must be finite and positive")
        if (max_daily_loss_inr is not None and max_drawdown_inr is not None
                and max_daily_loss_inr > max_drawdown_inr):
            raise EngineError("daily loss limit cannot exceed the drawdown limit")
        self.max_daily_loss_inr = float(max_daily_loss_inr) if max_daily_loss_inr is not None else None
        self.max_drawdown_inr = float(max_drawdown_inr) if max_drawdown_inr is not None else None
        self.entries_halted_reason: str | None = None
        self.entries_enabled = True
        unknown = set(self.strategies) - set(STRATEGIES) - set(self.rules)
        if unknown:
            raise EngineError(f"unregistered paper strategies: {', '.join(sorted(unknown))}")
        self.symbols: dict[str, SymbolDay] = {}
        self.trades: list[Trade] = []
        self.skipped: list[dict] = []
        self.closed_for_day = False
        #: When no live bid/ask is available (a replay), fills pay this assumed half-spread by bucket, in bp.
        self.half_spread = half_spread or {"mega": 2.0, "large": 4.0, "mid": 8.0, "small": 20.0}
        self.quotes: dict[str, tuple[float, float, datetime]] = {}  # symbol -> bid, ask, observation time
        self.last: dict[str, float] = {}            # symbol -> latest price, for the market's move since the open
        self.last_at: dict[str, datetime] = {}
        self.peak_session_pnl_inr = 0.0
        self.financial_safety_snapshot: dict | None = None
        self.financial_breach_trigger: str | None = None
        self.daily_up: bool | None = None           # set by the runner from the previous close; context only
        self.market: dict[str, dict] = {}           # symbol -> {"vwap", "depth_buy", "depth_sell"}: execution context

    # ----------------------------------------------------------------- setup
    def add_symbol(self, symbol: str, prev_close: float, bucket: str = "large") -> None:
        if prev_close <= 0:
            raise EngineError(f"{symbol}: previous close must be positive")
        self.symbols[symbol] = SymbolDay(symbol, prev_close, bucket)

    def set_opening(self, symbol: str, *, open_px: float, or_hi: float, or_lo: float) -> None:
        s = self.symbols[symbol]
        if not (or_lo <= open_px <= or_hi) or or_lo <= 0:
            raise EngineError(f"{symbol}: open {open_px} outside its own range {or_lo}-{or_hi}")
        s.open, s.or_hi, s.or_lo, s.day_hi, s.day_lo = open_px, or_hi, or_lo, or_hi, or_lo

    # ----------------------------------------------------------------- the stream
    def open_exposure(self) -> float:
        return sum(t.entry_px * t.qty for t in self.trades if t.is_open)

    def on_price(self, symbol: str, ts: datetime, price: float, *, bid: float | None = None,
                 ask: float | None = None) -> list[Trade]:
        """Feed one price, and the top of book when it is known. Signals fire on the last price; fills happen at
        the side of the book a real order would take - the ask to buy, the bid to sell. Returns the trades opened
        or closed by it."""
        if self.closed_for_day or symbol not in self.symbols or price <= 0:
            return []
        if bid and ask and 0 < bid <= ask:
            self.quotes[symbol] = (float(bid), float(ask), ts)
        s = self.symbols[symbol]
        if s.open is None or s.day_hi is None or s.day_lo is None:
            return []
        s.day_hi, s.day_lo = max(s.day_hi, price), min(s.day_lo, price)
        self.last[symbol] = price
        self.last_at[symbol] = ts
        changed = []
        for t in [t for t in self.trades if t.is_open and t.symbol == symbol]:
            why = self._exit_reason(t, price, ts)
            if why:
                if self._close(t, ts, price, why):
                    changed.append(t)
        self._update_loss_latch()
        clock = ts.time()
        if self.entries_enabled and self.entries_halted_reason is None and OR_END <= clock <= TRIGGER_END:
            for strat in self.strategies:
                if strat in s.done:
                    continue
                sig = self._signal(strat, s, price, clock)
                if sig:
                    t = self._open(strat, s, sig, ts, price)
                    if t:
                        changed.append(t)
        return changed

    def _update_loss_latch(self) -> None:
        """Stop opening positions after the approved daily-loss or equity-drawdown cap is reached."""
        if self.entries_halted_reason is not None:
            return
        closed = [trade for trade in self.trades if not trade.is_open]
        realized = sum(trade.net_pnl for trade in closed)
        unrealized = 0.0
        marked_positions: list[dict[str, object]] = []
        marks_complete = True
        for trade in self.trades:
            if not trade.is_open:
                continue
            mark = self.last.get(trade.symbol)
            mark_at = self.last_at.get(trade.symbol)
            quote = self.quotes.get(trade.symbol)
            if mark is None or mark_at is None or (self.require_observed_quote and quote is None):
                marks_complete = False
                continue
            sign = 1 if trade.side == "long" else -1
            estimated_exit_cost = self.costs.round_trip(
                turnover=trade.entry_px * trade.qty, segment=Segment.INTRADAY,
                bucket=trade.bucket, include_impact=False)["total"]
            position_pnl = sign * (mark - trade.entry_px) * trade.qty - estimated_exit_cost
            unrealized += position_pnl
            marked_positions.append({
                "trade_id": trade.trade_id, "symbol": trade.symbol, "side": trade.side,
                "quantity": trade.qty, "entry_price": trade.entry_px, "mark_price": mark,
                "mark_at": mark_at.isoformat(), "estimated_exit_cost_inr": estimated_exit_cost,
                "unrealized_net_pnl_inr": position_pnl,
                "quote_observed_at": quote[2].isoformat() if quote else None,
            })
        session_pnl = realized + unrealized
        self.peak_session_pnl_inr = max(self.peak_session_pnl_inr, session_pnl)
        drawdown = max(0.0, self.peak_session_pnl_inr - session_pnl)
        snapshot_body = {
            "schema": "fb.intraday-financial-safety-snapshot.v1", "day": self.day,
            "timestamp_timezone": "Asia/Kolkata",
            "daily_loss_limit_inr": self.max_daily_loss_inr,
            "drawdown_limit_inr": self.max_drawdown_inr,
            "realized_net_pnl_inr": realized, "unrealized_net_pnl_inr": unrealized,
            "session_net_pnl_inr": session_pnl, "peak_session_pnl_inr": self.peak_session_pnl_inr,
            "peak_to_valley_drawdown_inr": drawdown, "marks_complete": marks_complete,
            "closed_trade_ids": sorted(trade.trade_id for trade in closed),
            "marked_positions": sorted(marked_positions, key=lambda row: str(row["trade_id"])),
        }
        snapshot_sha256 = hashlib.sha256(json.dumps(
            snapshot_body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        self.financial_safety_snapshot = {**snapshot_body, "snapshot_sha256": snapshot_sha256}
        if not marks_complete:
            return
        if self.max_daily_loss_inr is not None and session_pnl <= -self.max_daily_loss_inr:
            self.financial_breach_trigger = "DAILY_LOSS_LIMIT"
        elif self.max_drawdown_inr is not None and drawdown >= self.max_drawdown_inr:
            self.financial_breach_trigger = "DRAWDOWN_LIMIT"
        if self.financial_breach_trigger is not None:
            self.entries_halted_reason = f"APPROVED_{self.financial_breach_trigger}"
            self.entries_enabled = False

    def halt_entries(self, reason: str) -> None:
        """Disable new entries while continuing to monitor and close existing positions."""
        if not isinstance(reason, str) or not reason.strip():
            raise EngineError("entry halt reason is required")
        self.entries_enabled = False
        self.entries_halted_reason = self.entries_halted_reason or reason

    def end_of_day(self, ts: datetime, prices: dict[str, float]) -> list[Trade]:
        out = []
        for t in self.trades:
            if t.is_open:
                px = prices.get(t.symbol) or t.entry_px
                if self._close(t, ts, px, "time"):
                    out.append(t)
        self.closed_for_day = True
        return out

    # ----------------------------------------------------------------- rules
    def _signal(self, strat: str, s: SymbolDay, price: float, clock: time):
        if strat in self.rules:
            rule = self.rules[strat]
            context = self.market.get(s.symbol, {})
            if any(context.get(key) is None for key in rule.requires):
                self.skipped.append({"symbol": s.symbol, "strategy": strat,
                                     "why": "missing required context: " + ", ".join(
                                         key for key in rule.requires if context.get(key) is None)})
                return None
            signal = rule.signal(s, price, clock, dict(context))
            if signal is not None and (len(signal) not in (2, 3) or signal[0] not in ("long", "short")):
                raise EngineError(f"{strat}: invalid paper signal")
            return signal
        if strat == "ORB":
            if s.or_hi is None or s.or_lo is None:
                return None
            if price > s.or_hi:
                return ("long", s.or_lo)
            if price < s.or_lo:
                return ("short", s.or_hi)
            return None
        if strat == "GAP":
            if s.open is None:
                return None
            gap = s.open / s.prev_close - 1.0
            if gap >= GAP_MIN and price < s.open and s.day_hi is not None:
                return ("short", s.day_hi)
            if gap <= -GAP_MIN and price > s.open and s.day_lo is not None:
                return ("long", s.day_lo)
            if abs(gap) < GAP_MIN:
                s.done.add("GAP")          # no gap today: nothing to fade
            return None
        raise EngineError(f"unknown strategy {strat!r}")

    def fill(self, symbol: str, price: float, *, buying: bool) -> tuple[float, float | None]:
        """The price a market order would get, and the quoted spread in bp: the live bid/ask when there is one,
        otherwise the last price moved by the bucket's assumed half-spread."""
        q = self.quotes.get(symbol)
        if q:
            bid, ask = q[:2]
            mid = (bid + ask) / 2
            return (ask if buying else bid), ((ask - bid) / mid * 1e4 if mid > 0 else None)
        hs = self.half_spread.get(self.symbols[symbol].bucket, 8.0) / 1e4
        return (price * (1 + hs) if buying else price * (1 - hs)), 2 * hs * 1e4

    def fill_at(self, symbol: str, price: float, *, buying: bool, ts: datetime
                ) -> tuple[float, float | None, str] | None:
        """Use this event's observed touch, or an explicitly research-only spread estimate.

        Live mode cannot consume a previous poll's quote or a synthetic half-spread as a
        fill. Replays may use the labeled estimate when tick/depth history is unavailable.
        """
        quote = self.quotes.get(symbol)
        if quote is not None and quote[2] == ts:
            bid, ask = quote[:2]
            mid = (bid + ask) / 2
            return (ask if buying else bid), ((ask - bid) / mid * 1e4 if mid > 0 else None), \
                "OBSERVED_TWO_SIDED_QUOTE"
        if self.require_observed_quote:
            return None
        estimated, spread = self.fill(symbol, price, buying=buying)
        return estimated, spread, "RESEARCH_ONLY_BUCKET_HALF_SPREAD_ESTIMATE"

    def _open(self, strat: str, s: SymbolDay, sig, ts: datetime, price: float):
        side, stop = sig[:2]
        if not isinstance(stop, (int, float)) or not 0 < stop < float("inf"):
            raise EngineError(f"{strat}: invalid stop")
        decision = price
        execution = self.fill_at(s.symbol, decision, buying=(side == "long"), ts=ts)
        if execution is None:
            self.skipped.append({"symbol": s.symbol, "strategy": strat,
                                 "why": "no current two-sided quote; executable paper entry refused"})
            return None
        price, spread, price_basis = execution
        per_share = (price - stop) if side == "long" else (stop - price)
        if per_share <= 0:
            s.done.add(strat)
            self.skipped.append({"symbol": s.symbol, "strategy": strat, "why": "price already beyond its stop"})
            return None
        qty = int(min(self.risk * self.account / per_share, MAX_WEIGHT * self.account / price))
        if qty < 1:
            s.done.add(strat)
            self.skipped.append({"symbol": s.symbol, "strategy": strat, "why": "one share is more than the risk budget"})
            return None
        if self.open_exposure() + qty * price > MAX_GROSS * self.account:
            self.skipped.append({"symbol": s.symbol, "strategy": strat, "why": "intraday exposure limit reached"})
            return None                    # not marked done: may open later when exposure frees up
        if len(sig) == 3:
            target = sig[2]
            if not isinstance(target, (int, float)) or not 0 < target < float("inf"):
                raise EngineError(f"{strat}: invalid target")
        elif strat == "GAP":
            target = s.prev_close
        else:
            target = price + TARGET_R * per_share if side == "long" else price - TARGET_R * per_share
        # Charge the exit-side spread as well as the statutory/broker charges.
        # A live quote's spread is measured; replay uses the bucket assumption.
        half_bp = (spread / 2 if spread is not None else self.half_spread.get(s.bucket, 8.0))
        exit_est = target * (1 - half_bp / 1e4 if side == "long" else 1 + half_bp / 1e4)
        reward = (exit_est - price if side == "long" else price - exit_est) * qty
        charges = self.costs.round_trip(turnover=price * qty, segment=Segment.INTRADAY,
                                        bucket=s.bucket, include_impact=False)["total"]
        if reward <= MIN_REWARD_COST_RATIO * charges:
            s.done.add(strat)
            self.skipped.append({"symbol": s.symbol, "strategy": strat,
                                 "why": "target reward does not cover projected round-trip costs",
                                 "projected_reward_inr": reward, "projected_costs_inr": charges})
            return None
        t = Trade(trade_id=f"{self.day}-{strat}-{s.symbol}", day=self.day, strategy=strat, symbol=s.symbol,
                  side=side, qty=qty, entry_ts=ts.isoformat(), entry_px=price, stop=stop, target=target,
                  bucket=s.bucket, entry_decision_px=decision, spread_bp=spread,
                  entry_price_basis=price_basis, **self.context(s, ts))
        mk = self.market.get(s.symbol) or {}
        t.entry_vwap = mk.get("vwap")
        t.entry_walk_bp = self.walk_cost_bp(mk.get("depth_sell" if side == "long" else "depth_buy"), qty)
        self.trades.append(t)
        s.done.add(strat)
        return t

    def set_market(self, symbol: str, *, vwap: float | None = None, depth_buy=None, depth_sell=None) -> None:
        """The day's VWAP and the visible order book for a symbol: recorded on trades, never used to fill them."""
        self.market[symbol] = {"vwap": vwap, "depth_buy": depth_buy or [], "depth_sell": depth_sell or []}

    @staticmethod
    def walk_cost_bp(levels, qty: int) -> float | None:
        """Average price of filling ``qty`` through the visible levels, against the best level, in bp. None if the
        visible book is empty or too thin to fill the order (the rest would be beyond what can be seen)."""
        if not levels or qty <= 0:
            return None
        left, cost, touch = qty, 0.0, levels[0][0]
        for px, q in levels:
            take = min(left, q)
            cost += take * px
            left -= take
            if left <= 0:
                break
        if left > 0 or not touch:
            return None
        return abs(cost / qty / touch - 1) * 1e4

    def market_since_open(self) -> float | None:
        """Equal-weighted return of every name with an open, from its open to its latest price - only prices
        already seen, so it is known at the moment of a decision."""
        r = [self.last[k] / v.open - 1.0 for k, v in self.symbols.items()
             if v.open is not None and k in self.last]
        return float(sum(r) / len(r)) if r else None

    def context(self, s: SymbolDay, ts: datetime) -> dict:
        opening = s.open
        return {"mkt_ret": self.market_since_open(), "daily_up": self.daily_up,
                "gap": opening / s.prev_close - 1.0 if opening and s.prev_close else None,
                "or_width": (s.or_hi - s.or_lo) / opening
                if opening and s.or_hi is not None and s.or_lo is not None else None,
                "entry_minute": ts.hour * 60 + ts.minute}

    @staticmethod
    def _exit_reason(t: Trade, price: float, ts: datetime) -> str | None:
        if ts.time() >= TIME_EXIT:
            return "time"
        if t.side == "long":
            if price <= t.stop:
                return "stop"
            if price >= t.target:
                return "target"
        else:
            if price >= t.stop:
                return "stop"
            if price <= t.target:
                return "target"
        return None

    def _close(self, t: Trade, ts: datetime, price: float, why: str) -> bool:
        decision = price
        execution = self.fill_at(t.symbol, decision, buying=(t.side == "short"), ts=ts)
        if execution is None:
            self.skipped.append({"symbol": t.symbol, "strategy": t.strategy,
                                 "why": "no current two-sided quote; executable paper exit refused",
                                 "position_unresolved": True})
            return False
        price, _, price_basis = execution
        t.exit_decision_px = decision
        t.exit_price_basis = price_basis
        t.exit_vwap = (self.market.get(t.symbol) or {}).get("vwap")
        t.exit_ts, t.exit_px, t.exit_reason = ts.isoformat(), price, why
        sign = 1 if t.side == "long" else -1
        t.gross_pnl = sign * (price - t.entry_px) * t.qty
        # The spread is now paid inside the fills, so the bucket's impact allowance is not charged on top of it.
        rt = self.costs.round_trip(turnover=t.entry_px * t.qty, segment=Segment.INTRADAY, bucket=t.bucket,
                                   include_impact=False)
        t.costs = rt["total"]
        sign = 1 if t.side == "long" else -1
        entry_decision = t.entry_decision_px
        slip = sign * ((t.entry_px - entry_decision) + (decision - price)) if entry_decision is not None else 0.0
        t.shortfall_bp = slip / t.entry_px * 1e4 if t.entry_px else 0.0
        t.net_pnl = t.gross_pnl - t.costs
        t.r_multiple = t.gross_pnl / t.risk_inr if t.risk_inr else 0.0
        return True

    # ----------------------------------------------------------------- summary
    def summary(self) -> dict:
        out: dict[str, dict[str, object]] = {}
        for strat in self.strategies:
            ts = [t for t in self.trades if t.strategy == strat and not t.is_open]
            if not ts:
                out[strat] = {"trades": 0}
                continue
            out[strat] = {"trades": len(ts), "wins": sum(1 for t in ts if t.net_pnl > 0),
                          "gross": sum(t.gross_pnl for t in ts), "costs": sum(t.costs for t in ts),
                          "net": sum(t.net_pnl for t in ts), "mean_r": sum(t.r_multiple for t in ts) / len(ts),
                          "positive_gross_below_costs": sum(1 for t in ts if 0 < t.gross_pnl <= t.costs),
                          "by_exit": {k: sum(1 for t in ts if t.exit_reason == k) for k in ("target", "stop", "time")}}
        return out
