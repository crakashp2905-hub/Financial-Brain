"""The OMS: an intent becomes a paper order, passes risk and rollout checks, and is journaled exactly once.

The Kite adapter is read-only for account/reconciliation queries. A shared build policy refuses all broker writes;
passing the rollout stage does not submit a physical order.

    submit(intent)       build the order (deterministic client id - submitting the same intent twice returns the
                         first order), run the risk gate, then by stage: AWAITING_APPROVAL (TICKET) or send
    approve(id, actor)   a human releases an AWAITING_APPROVAL paper order; an ``agent:`` actor is refused
    poll()               read the configured broker adapter's order book; physical Kite writes stay disabled
    cycle()              poll, then reconcile; a mismatch halts (kill switch + one stage down)
    end_of_day()         cancel what is still working, expire unapproved tickets, reconcile

The broker is the truth for an order's state: the journal follows it, never the other way. An order whose placement
timed out is UNKNOWN until the broker's book shows its tag; after ``UNKNOWN_GRACE`` polls without it, NOT_FOUND.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable

from . import killswitch as KS
from . import model as M
from . import reconcile as RC
from . import risk_gate as RG
from . import rollout as RO
from .broker import BrokerError, BrokerTimeout, QuoteSnapshot

UNKNOWN_GRACE = 3
PAPER_LIMITS = RO.SMALL


class OMS:
    def __init__(self, journal, broker, *, verdicts: dict[str, str], stage_path=None, ks_path=None,
                 banned: frozenset | None = None, baseline: dict | None = None, clock=None,
                 paper_limits: RG.Limits = PAPER_LIMITS,
                 account_daily_pnl_provider: Callable[[str], float] | None = None):
        self.j, self.b = journal, broker
        self.verdicts = verdicts
        self.stage_path, self.ks_path = stage_path, ks_path
        self.banned = banned                       # None = the ban list could not be read: every symbol refused
        self.baseline = baseline or {}
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.paper_limits = paper_limits
        self.account_daily_pnl_provider = account_daily_pnl_provider

    # ------------------------------------------------------------------ helpers

    @property
    def live_broker(self) -> bool:
        return getattr(self.b, "name", "") != "paper"

    def _stage(self) -> dict:
        return RO.load(self.stage_path)

    def _limits(self, strategy: str | None = None) -> RG.Limits | None:
        st = self._stage()
        verdict = self.verdicts.get(strategy) if strategy else None
        if not self.live_broker:
            return RO.limits(st, verdict) or self.paper_limits
        return RO.limits(st, verdict)

    def _context(self, o: M.Order, quote: QuoteSnapshot | None,
                 *, exclude_client_id: str | None = None) -> RG.Context:
        today = [x for x in self.j.orders(day=o.day)
                 if x.state not in (M.REJECTED_RISK, M.NEW) and x.client_id != exclude_client_id]
        pos = self.j.positions()
        k = (o.exchange, o.symbol)
        held = {kk: q for kk, q in pos.items()}
        for kk, q in self.baseline.items():
            held[kk] = held.get(kk, 0) + q
        ltp = quote.price if quote is not None else None
        prices = {kk: ltp for kk in [k]} if ltp else {}
        gross = sum(abs(q) * (prices.get(kk) or self._last_price(kk)) for kk, q in held.items())
        sent = [datetime.fromisoformat(e["at"]) for e in self.j.events() if e["state"] in (M.SUBMITTED, M.UNKNOWN)]
        failed = sum(x.state in (M.REJECTED, M.NOT_FOUND, M.UNKNOWN) for x in today)
        try:
            account_daily_pnl = (self.account_daily_pnl_provider(o.day)
                                 if self.account_daily_pnl_provider is not None else None)
        except Exception:  # noqa: BLE001 - unavailable accounting snapshot blocks order authorization
            account_daily_pnl = None
        return RG.Context(now=self.clock(), ltp=ltp, position_qty=held.get(k, 0), gross_inr=gross,
                          orders_today=len(today), notional_today=sum(x.notional for x in today),
                          live_same_side=any(x.symbol == o.symbol and x.side == o.side and x.state in M.LIVE | {M.AWAITING_APPROVAL, M.APPROVED}
                                             for x in today),
                          recent_order_times=sent,
                          quote_exchange_at=quote.exchange_at if quote else None,
                          quote_received_at=quote.received_at if quote else None,
                          quote_source=quote.source if quote else None,
                          account_daily_pnl_inr=account_daily_pnl,
                          failed_executions_today=failed,
                          banned=self.banned if self.banned is not None else frozenset({o.symbol}))

    def _last_price(self, k) -> float:
        fills = [o for o in self.j.orders() if (o.exchange, o.symbol) == k and o.avg_price]
        return fills[-1].avg_price if fills else 0.0

    def _save(self, o: M.Order, event: str, extra: str = "") -> M.Order:
        self.j.record(o, event, key_extra=extra)
        return o

    # ------------------------------------------------------------------ intents

    def submit(self, *, strategy: str, day: str, symbol: str, side: str, qty: int, limit_price: float,
               exchange: str = "NSE", product: str = "CNC", arrival_price: float | None = None,
               slice_no: int = 0, parent_id: str | None = None) -> M.Order:
        cid = M.client_id(strategy, day, symbol, side, qty, slice_no)
        existing = self.j.get(cid)
        if existing is not None:
            return existing                                # idempotent: the same intent is the same order
        o = M.Order(client_id=cid, strategy=strategy, day=day, symbol=symbol, exchange=exchange, side=side, qty=qty,
                    limit_price=limit_price, product=product, parent_id=parent_id,
                    arrival_price=arrival_price or limit_price)
        self._save(o, "CREATED")
        st = self._stage()
        lim = self._limits(strategy)
        why = []
        if lim is None:
            why.append(f"rollout stage {RO.NAMES[st['stage']]}: no live orders")
        if self.live_broker and not RO.eligible(st["stage"], self.verdicts.get(strategy)):
            why.append(f"strategy {strategy} is {self.verdicts.get(strategy)}; stage {RO.NAMES[st['stage']]} needs "
                       f"{RO.REQUIRED_VERDICT[st['stage']]}")
        if KS.load(self.ks_path).get("tripped"):
            why.append("kill switch tripped")
        if self.banned is None:
            why.append("today's F&O ban list could not be read")
        if lim is not None:
            try:
                quote = self.b.quote_snapshot([(exchange, symbol)]).get((exchange, symbol))
            except Exception as exc:  # noqa: BLE001 - any failed quote read must fail closed
                quote = None
                why.append(f"market quote unavailable: {exc}")
            why += RG.check(o, lim, self._context(o, quote))
        if why:
            return self._save(M.advance(o, M.REJECTED_RISK, reason="; ".join(why)), "RISK_REJECTED")
        if st["stage"] == RO.TICKET:
            return self._save(M.advance(o, M.AWAITING_APPROVAL), "AWAITING_APPROVAL")
        return self._send(self._save(M.advance(o, M.APPROVED), "AUTO_APPROVED"))

    def approve(self, client_id: str, actor: str) -> M.Order:
        if not actor or actor.startswith("agent:"):
            raise PermissionError("only a human may approve an order")
        o = self.j.get(client_id)
        if o is None or o.state != M.AWAITING_APPROVAL:
            raise M.OrderError(f"{client_id} is not awaiting approval")
        now = self.clock()
        if now.astimezone(RG.IST).date().isoformat() != o.day:
            return self._save(M.advance(o, M.CANCELLED, reason="approval rejected: original session has ended"),
                              "APPROVAL_EXPIRED")
        lim = self._limits(o.strategy)
        why = []
        if lim is None:
            why.append("risk limits are unavailable at approval time")
        if KS.load(self.ks_path).get("tripped"):
            why.append("kill switch tripped before approval")
        if self.banned is None:
            why.append("today's F&O ban list could not be read")
        if lim is not None:
            try:
                quote = self.b.quote_snapshot([(o.exchange, o.symbol)]).get((o.exchange, o.symbol))
            except Exception as exc:  # noqa: BLE001 - any failed quote read must fail closed
                quote = None
                why.append(f"market quote unavailable at approval: {exc}")
            why += RG.check(o, lim, self._context(o, quote, exclude_client_id=o.client_id))
        if why:
            return self._save(M.advance(o, M.CANCELLED, reason="approval risk recheck: " + "; ".join(why)),
                              "APPROVAL_BLOCKED")
        o = self._save(M.advance(o, M.APPROVED, meta={**o.meta, "approved_by": actor}), "HUMAN_APPROVED")
        return self._send(o)

    def decline(self, client_id: str, actor: str) -> M.Order:
        o = self.j.get(client_id)
        if o is None or o.state != M.AWAITING_APPROVAL:
            raise M.OrderError(f"{client_id} is not awaiting approval")
        return self._save(M.advance(o, M.CANCELLED, reason=f"declined by {actor}"), "DECLINED")

    def _send(self, o: M.Order) -> M.Order:
        if KS.load(self.ks_path).get("tripped"):
            return self._save(M.advance(o, M.CANCELLED, reason="kill switch tripped before sending"), "BLOCKED")
        try:
            bid = self.b.place(o)
        except BrokerTimeout as e:
            return self._save(M.advance(o, M.UNKNOWN, reason=str(e)), "PLACE_TIMEOUT")
        except BrokerError as e:
            return self._save(M.advance(o, M.REJECTED, reason=str(e)), "BROKER_REFUSED")
        except Exception as e:                             # a closed lock (LiveLocked) or anything else: not sent
            return self._save(M.advance(o, M.CANCELLED, reason=f"not sent: {e}"), "NOT_SENT")
        return self._save(M.advance(o, M.SUBMITTED, broker_id=bid), "SUBMITTED")

    # ------------------------------------------------------------------ the broker's view

    def poll(self) -> list[M.Order]:
        book = self.b.orders()
        by_id = {x.broker_id: x for x in book}
        by_tag = {x.tag: x for x in book if x.tag}
        changed = []
        for o in self.j.orders(states=M.LIVE):
            snap = by_id.get(o.broker_id) if o.broker_id else by_tag.get(o.client_id)
            if snap is None:
                if o.state == M.UNKNOWN:
                    n = int(o.meta.get("unknown_polls", 0)) + 1
                    if n >= UNKNOWN_GRACE:
                        changed.append(self._save(M.advance(o, M.NOT_FOUND, reason=f"absent from the broker's book "
                                                            f"after {n} polls"), "NOT_FOUND"))
                    else:
                        self._save(replace(o, meta={**o.meta, "unknown_polls": n}), "UNKNOWN_POLL", extra=str(n))
                continue
            to = snap.state
            if to == o.state and snap.filled_qty == o.filled_qty:
                continue
            if to == M.CANCELLED and snap.filled_qty and o.state in (M.SUBMITTED, M.UNKNOWN, M.OPEN) and snap.filled_qty < o.qty:
                o = self._save(M.advance(o, M.PARTIAL, filled_qty=snap.filled_qty, avg_price=snap.avg_price,
                                         broker_id=snap.broker_id), "BROKER_UPDATE", extra=str(snap.updated))
            o2 = M.advance(o, to, filled_qty=snap.filled_qty, avg_price=snap.avg_price, broker_id=snap.broker_id,
                           reason=snap.message or o.reason)
            if o2 is not o:
                changed.append(self._save(o2, "BROKER_UPDATE", extra=str(snap.updated)))
        return changed

    def cycle(self) -> dict:
        changed = self.poll()
        rec = RC.run(self.j, self.b, baseline=self.baseline, stage_path=self.stage_path, ks_path=self.ks_path,
                     halt=self.live_broker)
        chain = self.j.verify()
        if not chain["ok"] and self.live_broker:
            RO.demote(f"journal hash chain broken at {chain.get('broken_at')}", path=self.stage_path, journal=self.j,
                      broker=self.b, ks_path=self.ks_path)
        return {"changed": len(changed), "reconciled": rec["ok"], "chain": chain["ok"]}

    def end_of_day(self, day: str) -> dict:
        for o in self.j.orders(states={M.AWAITING_APPROVAL}, day=day):
            self._save(M.advance(o, M.CANCELLED, reason="session ended unapproved"), "EXPIRED_TICKET")
        for o in self.j.orders(states={M.OPEN, M.PARTIAL, M.SUBMITTED}, day=day):
            if o.broker_id:
                try:
                    self.b.cancel(o.broker_id)
                except BrokerError:
                    pass                                   # the poll below records whatever the broker says
        self.poll()
        return self.cycle()

    def cancel_paper_orders(self, client_ids: tuple[str, ...]) -> dict[str, tuple[str, str]]:
        """Latch SAFE_HOLD for this paper account and return targeted journal states and chain hashes.

        An unknown placement is looked up by client tag before cancellation is considered. A
        cancellation request is never recorded as a completed cancellation; a later broker poll
        must show a terminal state. The account-wide paper kill switch cancels all working paper
        orders, because it is the atomic control that prevents concurrent new submissions. This
        method refuses every non-paper broker adapter.
        """
        if self.live_broker or getattr(self.b, "name", "") != "paper":
            raise PermissionError("rollback cancellation dispatch is restricted to the paper broker")
        if (not client_ids or len(set(client_ids)) != len(client_ids)
                or any(not isinstance(client_id, str) or not client_id.strip() for client_id in client_ids)):
            raise ValueError("rollback requires distinct non-empty paper OMS client IDs")
        if not self.j.verify().get("ok"):
            raise RuntimeError("paper OMS journal must verify before rollback cancellation")
        orders = {order.client_id: order for order in self.j.orders()}
        missing = set(client_ids) - set(orders)
        if missing:
            raise ValueError(f"rollback paper order IDs are absent from the OMS journal: {sorted(missing)}")

        # Latch the paper kill switch before any reconciliation/cancel work so a concurrent
        # submit cannot slip in while rollback is being applied. It cancels the paper broker's
        # working orders and remains tripped after the operation.
        from . import killswitch as KS
        KS.trip("paper strategy rollback", self.b, path=self.ks_path, journal=self.j)

        # Resolve timed-out placements by broker tag before considering a cancel.
        self.poll()
        for client_id in client_ids:
            order = self.j.get(client_id)
            if order is None or order.state in M.TERMINAL:
                continue
            if order.state == M.NEW or order.state == M.AWAITING_APPROVAL:
                self._save(M.advance(order, M.CANCELLED, reason="paper rollback before broker submission"),
                           "ROLLBACK_CANCELED_BEFORE_SUBMISSION")
                continue
            if order.state == M.APPROVED:
                # A crash may have happened between approval journaling and the broker response.
                order = self._save(M.advance(order, M.UNKNOWN,
                                             reason="rollback found an ambiguous broker acknowledgement"),
                                   "ROLLBACK_ACK_UNKNOWN")
            if order.state in M.LIVE and order.broker_id:
                self.j.note("PAPER_ROLLBACK_CANCEL_REQUESTED",
                            {"client_id": client_id, "broker_id": order.broker_id,
                             "order_state": order.state},
                            key=f"paper-rollback-cancel|{client_id}|{order.broker_id}")
                try:
                    self.b.cancel(order.broker_id)
                except BrokerError as exc:
                    self.j.note("PAPER_ROLLBACK_CANCEL_ERROR",
                                {"client_id": client_id, "broker_id": order.broker_id,
                                 "error_type": type(exc).__name__},
                                key=f"paper-rollback-cancel-error|{client_id}|{order.broker_id}|{type(exc).__name__}")

        # The broker's order book, not the cancel call's return, determines terminal state.
        self.poll()
        verification = self.j.verify()
        if not verification.get("ok"):
            raise RuntimeError("paper OMS journal failed verification after rollback cancellation")
        results: dict[str, tuple[str, str]] = {}
        for client_id in client_ids:
            order = self.j.get(client_id)
            row = self.j.con.execute(
                "SELECT hash FROM oms_events WHERE client_id = ? ORDER BY seq DESC LIMIT 1", [client_id]
            ).fetchone()
            if order is None or row is None:
                raise RuntimeError("paper OMS rollback result lacks a durable order event")
            results[client_id] = (order.state, str(row[0]))
        return results
