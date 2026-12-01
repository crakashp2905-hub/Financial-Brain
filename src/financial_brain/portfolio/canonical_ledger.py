"""Append-only, source-bound event ledger for consolidated paper portfolios.

This is an event journal and deterministic position/cash projection. It does not infer fills
from signals or position snapshots: callers must submit explicit source-referenced events.
Legacy snapshots that lack fill provenance belong in an unresolved import report, not here.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterator

from .execution_evidence import ExecutionEvidenceError, is_execution_fill, require_executable_fill


class CanonicalLedgerError(ValueError):
    """An event is invalid, conflicting, or cannot be applied to the portfolio."""


class AssetClass(StrEnum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    OPTION = "OPTION"
    FUTURE = "FUTURE"
    MUTUAL_FUND = "MUTUAL_FUND"


class EventKind(StrEnum):
    CASH_FLOW = "CASH_FLOW"
    CASH_DISTRIBUTION = "CASH_DISTRIBUTION"
    CASH_RECEIVABLE = "CASH_RECEIVABLE"
    FILL = "FILL"
    EXPIRY_SETTLEMENT = "EXPIRY_SETTLEMENT"
    POSITION_ADJUSTMENT = "POSITION_ADJUSTMENT"
    FEE = "FEE"
    MARK = "MARK"
    UNRESOLVED_POSITION = "UNRESOLVED_POSITION"


_HASH = re.compile(r"^[0-9a-f]{64}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _event_chain_step(previous_sha256: str, sequence: int, account_id: str,
                      payload_sha256: str) -> str:
    material = f"{previous_sha256}:{sequence}:{account_id}:{payload_sha256}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:  # Decimal raises several input-specific exceptions.
        raise CanonicalLedgerError(f"{field} must be a decimal") from exc
    if not result.is_finite():
        raise CanonicalLedgerError(f"{field} must be finite")
    return result


def _required_decimal(value: Decimal | str | int | None, field: str) -> Decimal:
    if value is None:
        raise CanonicalLedgerError(f"{field} is required")
    return _decimal(value, field)


@dataclass(frozen=True)
class PortfolioEvent:
    """One immutable portfolio event with source identity and explicit evidence provenance."""

    account_id: str
    sleeve_id: str
    source_system: str
    source_event_id: str
    source_sha256: str
    event_kind: EventKind
    occurred_at: str
    currency: str = "INR"
    asset_class: AssetClass | None = None
    instrument_id: str | None = None
    side: str | None = None
    quantity: Decimal | str | int | None = None
    price: Decimal | str | int | None = None
    multiplier: Decimal | str | int = Decimal("1")
    cash_delta: Decimal | str | int | None = None
    evidence_class: str = "LOCAL_PAPER"
    metadata: dict[str, object] | None = None
    position_action: str | None = None

    def normalized(self) -> dict[str, object]:
        if not all(isinstance(value, str) and value.strip() for value in
                   (self.account_id, self.sleeve_id, self.source_system, self.source_event_id)):
            raise CanonicalLedgerError("account, sleeve, source system and source event id are required")
        if not _HASH.fullmatch(self.source_sha256):
            raise CanonicalLedgerError("source_sha256 must be a lowercase SHA-256 hex digest")
        if not _CURRENCY.fullmatch(self.currency):
            raise CanonicalLedgerError("currency must be a three-letter uppercase code")
        if not isinstance(self.evidence_class, str) or not self.evidence_class.strip():
            raise CanonicalLedgerError("evidence_class is required")
        try:
            timestamp = datetime.fromisoformat(self.occurred_at.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise CanonicalLedgerError("occurred_at must be an ISO timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise CanonicalLedgerError("occurred_at must include a timezone")

        row: dict[str, object] = {
            "account_id": self.account_id.strip(), "sleeve_id": self.sleeve_id.strip(),
            "source_system": self.source_system.strip(), "source_event_id": self.source_event_id.strip(),
            "source_sha256": self.source_sha256, "event_kind": EventKind(self.event_kind).value,
            "occurred_at": timestamp.astimezone(timezone.utc).isoformat(), "currency": self.currency,
            "asset_class": AssetClass(self.asset_class).value if self.asset_class is not None else None,
            "instrument_id": self.instrument_id.strip() if self.instrument_id else None,
            "side": self.side.upper() if self.side else None,
            "position_action": self.position_action.upper() if self.position_action else None,
            "quantity": format(_decimal(self.quantity, "quantity"), "f") if self.quantity is not None else None,
            "price": format(_decimal(self.price, "price"), "f") if self.price is not None else None,
            "multiplier": format(_decimal(self.multiplier, "multiplier"), "f"),
            "cash_delta": format(_decimal(self.cash_delta, "cash_delta"), "f") if self.cash_delta is not None else None,
            "evidence_class": self.evidence_class.strip(),
            "metadata": self.metadata or {},
        }
        if not isinstance(row["metadata"], dict):
            raise CanonicalLedgerError("metadata must be an object")

        kind = EventKind(str(row["event_kind"]))
        try:
            require_executable_fill(kind.value, str(row["evidence_class"]), row["metadata"])
        except ExecutionEvidenceError as exc:
            raise CanonicalLedgerError(str(exc)) from exc
        if kind in {EventKind.FILL, EventKind.EXPIRY_SETTLEMENT}:
            if not row["asset_class"] or not row["instrument_id"] or row["side"] not in {"BUY", "SELL"}:
                raise CanonicalLedgerError("a fill needs asset class, instrument id and BUY/SELL side")
            action = row["position_action"]
            if action is not None and action not in {"BUY", "SELL", "SELL_SHORT", "BUY_TO_COVER"}:
                raise CanonicalLedgerError("position_action must be BUY, SELL, SELL_SHORT or BUY_TO_COVER")
            if action in {"BUY", "BUY_TO_COVER"} and row["side"] != "BUY":
                raise CanonicalLedgerError("buy position actions require BUY execution side")
            if action in {"SELL", "SELL_SHORT"} and row["side"] != "SELL":
                raise CanonicalLedgerError("sell position actions require SELL execution side")
            quantity = _required_decimal(self.quantity, "quantity")
            price = _required_decimal(self.price, "price")
            multiplier = _decimal(self.multiplier, "multiplier")
            price_invalid = price < 0 if kind is EventKind.EXPIRY_SETTLEMENT else price <= 0
            if quantity <= 0 or price_invalid or multiplier <= 0 or self.cash_delta is not None:
                raise CanonicalLedgerError("fill quantity and multiplier must be positive; price must be positive "
                                           "except for zero-value expiry settlement; omit cash_delta")
            if kind is EventKind.EXPIRY_SETTLEMENT and AssetClass(str(row["asset_class"])) is not AssetClass.OPTION:
                raise CanonicalLedgerError("expiry settlement events must close an option position")
        elif kind is EventKind.MARK:
            if not row["asset_class"] or not row["instrument_id"] or _required_decimal(self.price, "price") <= 0:
                raise CanonicalLedgerError("a mark needs asset class, instrument id and positive price")
            if (self.quantity is not None or self.cash_delta is not None
                    or row["side"] is not None or row["position_action"] is not None):
                raise CanonicalLedgerError("a mark cannot carry execution side/action, quantity or cash")
        elif kind is EventKind.POSITION_ADJUSTMENT:
            metadata = row["metadata"]
            ratio = _required_decimal(self.quantity, "quantity")
            if (not row["asset_class"] or AssetClass(str(row["asset_class"])) not in
                    {AssetClass.EQUITY, AssetClass.ETF} or not row["instrument_id"]):
                raise CanonicalLedgerError("a split adjustment needs an equity or ETF instrument")
            if (not isinstance(metadata, dict) or metadata.get("action_type") != "SPLIT"
                    or ratio <= 0 or ratio == 1):
                raise CanonicalLedgerError("a split adjustment needs a non-unit positive ratio")
            if not all(isinstance(metadata.get(key), str) and metadata[key].strip()
                       for key in ("action_id", "source_reference")):
                raise CanonicalLedgerError("a split adjustment needs source action identity and reference")
            if row["side"] is not None or row["position_action"] is not None \
                    or self.price is not None or self.cash_delta is not None:
                raise CanonicalLedgerError("a split adjustment cannot carry execution price, side or cash")
        elif kind is EventKind.CASH_DISTRIBUTION:
            metadata = row["metadata"]
            gross = _required_decimal(metadata.get("gross_amount") if isinstance(metadata, dict) else None,
                                      "gross_amount")
            withholding = _decimal(metadata.get("withholding_amount", "0")
                                   if isinstance(metadata, dict) else "0", "withholding_amount")
            quantity = _required_decimal(self.quantity, "quantity")
            rate = _required_decimal(self.price, "price")
            net = _required_decimal(self.cash_delta, "cash_delta")
            if (not row["asset_class"] or AssetClass(str(row["asset_class"])) not in
                    {AssetClass.EQUITY, AssetClass.ETF} or not row["instrument_id"]):
                raise CanonicalLedgerError("a cash distribution needs an equity or ETF instrument")
            if (not isinstance(metadata, dict) or metadata.get("action_type") != "CASH_DISTRIBUTION"
                    or gross < 0 or withholding < 0 or withholding > gross
                    or quantity <= 0 or rate <= 0 or gross != quantity * rate
                    or net != gross - withholding):
                raise CanonicalLedgerError("cash distribution gross, withholding, entitlement and net must reconcile")
            if not all(isinstance(metadata.get(key), str) and metadata[key].strip()
                       for key in ("action_id", "source_reference")):
                raise CanonicalLedgerError("a cash distribution needs source action identity and reference")
            if row["side"] is not None or row["position_action"] is not None:
                raise CanonicalLedgerError("a cash distribution is not an execution fill")
        elif kind is EventKind.CASH_RECEIVABLE:
            metadata = row["metadata"]
            amount = _required_decimal(metadata.get("amount") if isinstance(metadata, dict) else None,
                                       "receivable amount")
            action = metadata.get("action") if isinstance(metadata, dict) else None
            receivable_id = metadata.get("receivable_id") if isinstance(metadata, dict) else None
            cash_delta = _required_decimal(self.cash_delta, "cash_delta")
            if (action not in {"RECOGNIZE", "SETTLE"} or not isinstance(receivable_id, str)
                    or not receivable_id.strip() or amount <= 0):
                raise CanonicalLedgerError("cash receivable needs an action, identity and positive amount")
            expected_delta = -amount if action == "RECOGNIZE" else amount
            if cash_delta != expected_delta:
                raise CanonicalLedgerError("cash receivable transfer does not reconcile to its amount")
            if action == "SETTLE" and (
                row["evidence_class"] != "OBSERVED_PAYOUT_EVIDENCE"
                or not all(isinstance(metadata.get(key), str) and metadata[key].strip()
                           for key in ("source_id", "source_reference"))
            ):
                raise CanonicalLedgerError("receivable settlement needs observed payout evidence")
            if self.quantity is not None or self.price is not None or self.instrument_id is not None \
                    or row["side"] is not None or row["position_action"] is not None:
                raise CanonicalLedgerError("cash receivable cannot contain instrument or execution fields")
        elif kind in {EventKind.CASH_FLOW, EventKind.FEE}:
            amount = _required_decimal(self.cash_delta, "cash_delta")
            if self.quantity is not None or self.price is not None or self.instrument_id is not None:
                raise CanonicalLedgerError("cash events cannot contain instrument, quantity or price")
            if kind is EventKind.FEE and amount > 0:
                raise CanonicalLedgerError("fee cash_delta must be zero or negative")
        elif kind is EventKind.UNRESOLVED_POSITION:
            if not row["instrument_id"] or self.quantity is None:
                raise CanonicalLedgerError("unresolved position needs an instrument id and reported quantity")
            if self.price is not None or self.cash_delta is not None:
                raise CanonicalLedgerError("unresolved position snapshots cannot change cash or set a mark")
        return row


@dataclass
class _Position:
    asset_class: str
    instrument_id: str
    quantity: Decimal
    average_cost: Decimal
    realized_pnl: Decimal
    mark: Decimal | None
    mark_at: str | None
    currency: str
    multiplier: Decimal
    sleeves: set[str]


def _is_opening_balance(event: dict[str, object]) -> bool:
    metadata = event.get("metadata")
    return (event.get("event_kind") == EventKind.CASH_FLOW.value and isinstance(metadata, dict)
            and metadata.get("cash_flow_type") == "OPENING_BALANCE")


def _resolved_legacy_event_ids(events: list[dict[str, object]]) -> set[str]:
    """Return unresolved IDs closed by a complete, explicitly sourced broker receipt set."""
    resolved: set[str] = set()
    fills = [event for event in events if is_execution_fill(event)]
    for unresolved in events:
        if unresolved.get("event_kind") != EventKind.UNRESOLVED_POSITION.value:
            continue
        unresolved_id = unresolved.get("source_event_id")
        metadata = unresolved.get("metadata")
        if not isinstance(unresolved_id, str) or not isinstance(metadata, dict):
            continue
        legacy_id = metadata.get("legacy_trade_id")
        trade_side = metadata.get("trade_side")
        if not isinstance(legacy_id, str) or trade_side not in {"long", "short"}:
            continue
        expected_side = "SELL" if trade_side == "long" else "BUY"
        try:
            required_quantity = Decimal(str(unresolved["quantity"]))
            unresolved_at = datetime.fromisoformat(str(unresolved["occurred_at"]))
        except (KeyError, ValueError, ArithmeticError):
            continue
        receipts: list[dict[str, object]] = []
        for fill in fills:
            fill_metadata = fill.get("metadata")
            if not isinstance(fill_metadata, dict):
                continue
            if (fill.get("source_system") != "BROKER_EXECUTION_RECEIPT"
                    or fill.get("evidence_class") != "BROKER_EXECUTION_RECEIPT"
                    or fill_metadata.get("resolves_unresolved_event_id") != unresolved_id
                    or fill_metadata.get("legacy_trade_id") != legacy_id
                    or not fill_metadata.get("broker_order_id")
                    or fill_metadata.get("broker_trade_id") != fill.get("source_event_id")
                    or fill.get("instrument_id") != unresolved.get("instrument_id")
                    or fill.get("side") != expected_side):
                continue
            try:
                fill_at = datetime.fromisoformat(str(fill["occurred_at"]))
                quantity = Decimal(str(fill["quantity"]))
            except (KeyError, ValueError, ArithmeticError):
                continue
            if fill_at < unresolved_at or quantity <= 0:
                continue
            receipts.append(fill)
        try:
            receipt_quantity = sum((Decimal(str(fill["quantity"])) for fill in receipts), Decimal(0))
        except (KeyError, ArithmeticError):
            continue
        if receipts and receipt_quantity == required_quantity:
            resolved.add(unresolved_id)
    return resolved


class CanonicalPortfolioLedger:
    """SQLite event store with idempotent imports and as-of cash/position snapshots."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS portfolio_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL, sleeve_id TEXT NOT NULL,
                source_system TEXT NOT NULL, source_event_id TEXT NOT NULL,
                source_sha256 TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
                event_json TEXT NOT NULL,
                UNIQUE (account_id, source_system, source_event_id))""")
            con.execute("""CREATE TABLE IF NOT EXISTS portfolio_event_checkpoints (
                checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                event_count INTEGER NOT NULL,
                last_sequence INTEGER NOT NULL,
                chain_sha256 TEXT NOT NULL)""")
            con.execute("CREATE TRIGGER IF NOT EXISTS portfolio_events_no_update "
                        "BEFORE UPDATE ON portfolio_events BEGIN "
                        "SELECT RAISE(ABORT,'canonical portfolio events are immutable'); END")
            con.execute("CREATE TRIGGER IF NOT EXISTS portfolio_events_no_delete "
                        "BEFORE DELETE ON portfolio_events BEGIN "
                        "SELECT RAISE(ABORT,'canonical portfolio events are immutable'); END")
            con.execute("CREATE TRIGGER IF NOT EXISTS portfolio_checkpoints_no_update "
                        "BEFORE UPDATE ON portfolio_event_checkpoints BEGIN "
                        "SELECT RAISE(ABORT,'canonical portfolio checkpoints are immutable'); END")
            con.execute("CREATE TRIGGER IF NOT EXISTS portfolio_checkpoints_no_delete "
                        "BEFORE DELETE ON portfolio_event_checkpoints BEGIN "
                        "SELECT RAISE(ABORT,'canonical portfolio checkpoints are immutable'); END")
            # One-time local baseline for accounts created before checkpoint support.
            account_ids = [str(row[0]) for row in con.execute(
                "SELECT DISTINCT account_id FROM portfolio_events ORDER BY account_id").fetchall()]
            for account_id in account_ids:
                exists = con.execute(
                    "SELECT 1 FROM portfolio_event_checkpoints WHERE account_id=? LIMIT 1",
                    (account_id,),
                ).fetchone()
                if exists is None:
                    self._append_checkpoint(con, account_id)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        con = self._connect()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def append(self, event: PortfolioEvent) -> bool:
        """Append an event after validating its account transition in the same transaction."""
        row = event.normalized()
        body = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
        payload_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("""SELECT payload_sha256 FROM portfolio_events
                WHERE account_id=? AND source_system=? AND source_event_id=?""",
                              (row["account_id"], row["source_system"], row["source_event_id"])).fetchone()
            if old is not None:
                if old["payload_sha256"] != payload_hash:
                    raise CanonicalLedgerError("source event id was replayed with different content")
                return False
            con.execute("""INSERT INTO portfolio_events
                (account_id,sleeve_id,source_system,source_event_id,source_sha256,payload_sha256,event_json)
                VALUES (?,?,?,?,?,?,?)""",
                        (row["account_id"], row["sleeve_id"], row["source_system"], row["source_event_id"],
                         row["source_sha256"], payload_hash, body))
            self._validate_position_transitions(con, str(row["account_id"]))
            self._append_checkpoint(con, str(row["account_id"]))
        return True

    def import_events(self, events: list[PortfolioEvent]) -> dict[str, int]:
        """Import a source batch atomically; reject the entire batch if any event is invalid/conflicting."""
        normalized = [event.normalized() for event in events]
        payloads = [json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) for row in normalized]
        hashes = [hashlib.sha256(body.encode("utf-8")).hexdigest() for body in payloads]
        added = 0
        changed_accounts: set[str] = set()
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            for row, body, payload_hash in zip(normalized, payloads, hashes):
                old = con.execute("""SELECT payload_sha256 FROM portfolio_events
                    WHERE account_id=? AND source_system=? AND source_event_id=?""",
                                  (row["account_id"], row["source_system"], row["source_event_id"])).fetchone()
                if old is not None:
                    if old["payload_sha256"] != payload_hash:
                        raise CanonicalLedgerError("source event id was replayed with different content")
                    continue
                con.execute("""INSERT INTO portfolio_events
                    (account_id,sleeve_id,source_system,source_event_id,source_sha256,payload_sha256,event_json)
                    VALUES (?,?,?,?,?,?,?)""",
                            (row["account_id"], row["sleeve_id"], row["source_system"], row["source_event_id"],
                             row["source_sha256"], payload_hash, body))
                added += 1
                changed_accounts.add(str(row["account_id"]))
            for account_id in sorted(changed_accounts):
                self._validate_position_transitions(con, account_id)
                self._append_checkpoint(con, account_id)
        return {"received": len(events), "added": added, "already_present": len(events) - added}

    @staticmethod
    def _validate_position_transitions(con: sqlite3.Connection, account_id: str) -> None:
        """Reject state-invalid explicit position actions before their transaction commits.

        Snapshot projection repeats these checks defensively. Running them against the
        transaction's candidate state first prevents a bad fill from becoming durable.
        Legacy rows without position_action retain their documented v1 projection rules.
        """
        rows = con.execute(
            "SELECT event_json FROM portfolio_events WHERE account_id=? "
            "ORDER BY json_extract(event_json, '$.occurred_at'), sequence", (account_id,)
        ).fetchall()
        positions: dict[tuple[str, str, str], tuple[Decimal, str, Decimal]] = {}
        receivables: dict[tuple[str, str], Decimal] = {}
        broker_trade_ids: set[str] = set()
        for stored in rows:
            row = json.loads(stored[0])
            kind = row.get("event_kind")
            if kind == EventKind.CASH_RECEIVABLE.value:
                metadata = row["metadata"]
                receivable_key = (str(row["currency"]), str(metadata["receivable_id"]))
                amount = Decimal(str(metadata["amount"]))
                if metadata["action"] == "RECOGNIZE":
                    if receivable_key in receivables:
                        raise CanonicalLedgerError("cash receivable was recognized more than once")
                    receivables[receivable_key] = amount
                else:
                    outstanding = receivables.get(receivable_key, Decimal(0))
                    if outstanding <= 0 or amount > outstanding:
                        raise CanonicalLedgerError("cash receivable settlement exceeds an outstanding claim")
                    receivables[receivable_key] = outstanding - amount
                continue
            if kind == EventKind.POSITION_ADJUSTMENT.value:
                identity = (str(row["asset_class"]), str(row["instrument_id"]))
                matched = [key for key, value in positions.items()
                           if key[:2] == identity and value[0] != 0]
                if not matched:
                    raise CanonicalLedgerError("split adjustment requires an existing open position")
                ratio = Decimal(str(row["quantity"]))
                for key in matched:
                    old_quantity, old_currency, old_multiplier = positions[key]
                    if old_currency != row["currency"] or old_multiplier != Decimal(str(row["multiplier"])):
                        raise CanonicalLedgerError("split adjustment position identity does not match")
                    positions[key] = (old_quantity * ratio, old_currency, old_multiplier)
                continue
            if kind not in {EventKind.FILL.value, EventKind.EXPIRY_SETTLEMENT.value}:
                continue
            metadata = row.get("metadata")
            if row.get("evidence_class") == "BROKER_EXECUTION_RECEIPT":
                trade_id = metadata.get("broker_trade_id") if isinstance(metadata, dict) else None
                order_id = metadata.get("broker_order_id") if isinstance(metadata, dict) else None
                if (row.get("event_kind") != EventKind.FILL.value or not isinstance(trade_id, str)
                        or not trade_id.strip() or trade_id != row.get("source_event_id")
                        or not isinstance(order_id, str) or not order_id.strip()):
                    raise CanonicalLedgerError("broker execution fill needs matching trade and order receipt IDs")
                if trade_id in broker_trade_ids:
                    raise CanonicalLedgerError("broker trade receipt ID is duplicated within the account")
                broker_trade_ids.add(trade_id)
            key = (str(row["asset_class"]), str(row["instrument_id"]), str(row["sleeve_id"]))
            quantity = Decimal(str(row["quantity"]))
            multiplier = Decimal(str(row["multiplier"]))
            old_quantity, old_currency, old_multiplier = positions.get(
                key, (Decimal(0), str(row["currency"]), multiplier))
            if old_currency != row["currency"]:
                raise CanonicalLedgerError("one instrument position cannot mix currencies")
            if old_multiplier != multiplier:
                raise CanonicalLedgerError("one instrument position cannot mix contract multipliers")
            action = row.get("position_action")
            if action is None:
                action = str(row["side"])
            if action == "SELL_SHORT" and old_quantity > 0:
                raise CanonicalLedgerError("SELL_SHORT cannot increase or cross an open long position")
            if action == "BUY_TO_COVER" and (old_quantity >= 0 or quantity > abs(old_quantity)):
                raise CanonicalLedgerError("BUY_TO_COVER must not exceed an existing short position")
            if action == "SELL" and row.get("position_action") is not None \
                    and (old_quantity <= 0 or quantity > old_quantity):
                raise CanonicalLedgerError("SELL must close no more than an existing long position")
            if action == "BUY" and row.get("position_action") is not None and old_quantity < 0:
                raise CanonicalLedgerError("BUY cannot cover an existing short; use BUY_TO_COVER")
            signed = quantity if action in {"BUY", "BUY_TO_COVER"} else -quantity
            positions[key] = (old_quantity + signed, old_currency, old_multiplier)

    def events(self, account_id: str, *, as_of: str | None = None) -> list[dict[str, object]]:
        """Read immutable source events up to an optional timezone-aware as-of timestamp."""
        sql = "SELECT event_json FROM portfolio_events WHERE account_id=?"
        args: list[object] = [account_id]
        if as_of is not None:
            normalized = PortfolioEvent(
                account_id="validation", sleeve_id="validation", source_system="validation",
                source_event_id="validation", source_sha256="0" * 64, event_kind=EventKind.CASH_FLOW,
                occurred_at=as_of, cash_delta="0").normalized()["occurred_at"]
            sql += " AND json_extract(event_json, '$.occurred_at') <= ?"
            args.append(normalized)
        sql += " ORDER BY json_extract(event_json, '$.occurred_at'), sequence"
        with self._connection() as con:
            return [json.loads(row[0]) for row in con.execute(sql, args).fetchall()]

    def account_ids(self) -> list[str]:
        """Return known accounts in stable order for migration and audit reports."""
        with self._connection() as con:
            return [row[0] for row in con.execute(
                "SELECT DISTINCT account_id FROM portfolio_events ORDER BY account_id").fetchall()]

    def verify_import(self, events: list[PortfolioEvent]) -> dict[str, int]:
        """Verify each normalized source event is present byte-for-byte by its canonical payload hash."""
        missing = mismatched = 0
        with self._connection() as con:
            for event in events:
                row = event.normalized()
                body = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
                expected_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
                stored = con.execute("""SELECT payload_sha256 FROM portfolio_events
                    WHERE account_id=? AND source_system=? AND source_event_id=?""",
                                     (row["account_id"], row["source_system"], row["source_event_id"])).fetchone()
                if stored is None:
                    missing += 1
                elif stored[0] != expected_hash:
                    mismatched += 1
        return {"verified": len(events) - missing - mismatched, "missing": missing, "mismatched": mismatched}

    def append_execution_receipt_resolution(
        self, account_id: str, unresolved_event_id: str, receipts: list[PortfolioEvent]
    ) -> dict[str, int]:
        """Append a complete broker-receipt-backed close for one unresolved legacy trade.

        The caller must retain and verify the original broker receipt artifact. This method
        binds receipt IDs and content hashes to the unresolved trade; it does not authenticate
        a broker or independently attest that caller-supplied receipt bytes are genuine.
        """
        if not receipts:
            raise CanonicalLedgerError("at least one broker execution receipt is required")
        existing = self.events(account_id)
        unresolved = next((row for row in existing
                           if row.get("source_event_id") == unresolved_event_id
                           and row.get("event_kind") == EventKind.UNRESOLVED_POSITION.value), None)
        if unresolved is None:
            raise CanonicalLedgerError("unresolved source event was not found in the account")
        normalized_receipts = [receipt.normalized() for receipt in receipts]
        combined: dict[tuple[str, str], dict[str, object]] = {
            (str(row["source_system"]), str(row["source_event_id"])): row for row in existing
        }
        for row in normalized_receipts:
            if row["account_id"] != account_id:
                raise CanonicalLedgerError("execution receipt account does not match unresolved position")
            key = (str(row["source_system"]), str(row["source_event_id"]))
            prior = combined.get(key)
            if prior is not None and prior != row:
                raise CanonicalLedgerError("broker receipt ID was replayed with different content")
            combined[key] = row
        if unresolved_event_id not in _resolved_legacy_event_ids(list(combined.values())):
            raise CanonicalLedgerError("broker receipt set does not exactly resolve the legacy position")
        return self.import_events(receipts)

    def event_count(self) -> int:
        """Return the total append-only journal event count."""
        with self._connection() as con:
            return int(con.execute("SELECT COUNT(*) FROM portfolio_events").fetchone()[0])

    def _append_checkpoint(self, con: sqlite3.Connection, account_id: str) -> None:
        """Append an immutable local count/head/hash anchor after an account write."""
        prior = con.execute(
            "SELECT event_count,last_sequence,chain_sha256 FROM portfolio_event_checkpoints "
            "WHERE account_id=? ORDER BY checkpoint_id DESC LIMIT 1", (account_id,),
        ).fetchone()
        if prior is None:
            count = 0
            last_sequence = 0
            chain = hashlib.sha256(b"fb.canonical_portfolio_ledger.v1").hexdigest()
        else:
            count, last_sequence, chain = int(prior["event_count"]), int(prior["last_sequence"]), str(prior["chain_sha256"])
        rows = con.execute(
            "SELECT sequence,account_id,payload_sha256 FROM portfolio_events "
            "WHERE account_id=? AND sequence>? ORDER BY sequence", (account_id, last_sequence),
        ).fetchall()
        if not rows:
            return
        for row in rows:
            chain = _event_chain_step(chain, int(row["sequence"]), str(row["account_id"]),
                                      str(row["payload_sha256"]))
        count += len(rows)
        last_sequence = int(rows[-1]["sequence"])
        con.execute(
            "INSERT INTO portfolio_event_checkpoints(account_id,event_count,last_sequence,chain_sha256) "
            "VALUES (?,?,?,?)", (account_id, count, last_sequence, chain),
        )

    def integrity_report(self, account_id: str | None = None) -> dict[str, object]:
        """Verify event hashes and the latest local append-only count/head/hash checkpoint."""
        sql = "SELECT sequence, account_id, payload_sha256, event_json FROM portfolio_events"
        args: tuple[object, ...] = ()
        if account_id is not None:
            if not isinstance(account_id, str) or not account_id.strip():
                raise CanonicalLedgerError("account_id must be nonempty when supplied")
            sql += " WHERE account_id=?"
            args = (account_id,)
        sql += " ORDER BY sequence"
        invalid: list[int] = []
        digest_rows: list[dict[str, object]] = []
        with self._connection() as con:
            rows = con.execute(sql, args).fetchall()
        for row in rows:
            sequence = int(row["sequence"])
            try:
                payload = json.loads(str(row["event_json"]))
                if not isinstance(payload, dict) or payload.get("account_id") != row["account_id"]:
                    raise ValueError("event identity mismatch")
                canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
                actual_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                if actual_hash != row["payload_sha256"]:
                    raise ValueError("payload hash mismatch")
                digest_rows.append({"sequence": sequence, "account_id": row["account_id"],
                                    "payload_sha256": actual_hash})
            except (TypeError, ValueError, json.JSONDecodeError):
                invalid.append(sequence)
        checkpoint_state: list[dict[str, object]] = []
        with self._connection() as con:
            account_ids = ([account_id] if account_id is not None else sorted(
                {str(row["account_id"]) for row in rows} | {
                    str(row[0]) for row in con.execute(
                        "SELECT DISTINCT account_id FROM portfolio_event_checkpoints").fetchall()
                }))
            for current_account in account_ids:
                checkpoint = con.execute(
                    "SELECT event_count,last_sequence,chain_sha256 FROM portfolio_event_checkpoints "
                    "WHERE account_id=? ORDER BY checkpoint_id DESC LIMIT 1", (current_account,),
                ).fetchone()
                account_rows = [row for row in rows if str(row["account_id"]) == current_account]
                chain = hashlib.sha256(b"fb.canonical_portfolio_ledger.v1").hexdigest()
                for row in account_rows:
                    chain = _event_chain_step(chain, int(row["sequence"]), current_account,
                                              str(row["payload_sha256"]))
                count = len(account_rows)
                last_sequence = int(account_rows[-1]["sequence"]) if account_rows else 0
                mismatch = (checkpoint is None and count > 0) or (
                    checkpoint is not None and (
                        int(checkpoint["event_count"]) != count
                        or int(checkpoint["last_sequence"]) != last_sequence
                        or str(checkpoint["chain_sha256"]) != chain
                    )
                )
                if mismatch:
                    invalid.append(-1)
                checkpoint_state.append({"account_id": current_account, "event_count": count,
                                         "last_sequence": last_sequence, "chain_sha256": chain,
                                         "checkpoint_valid": not mismatch})
        report_body: dict[str, object] = {"account_id": account_id, "event_count": len(rows),
                                          "valid_count": len(digest_rows), "invalid_sequences": invalid,
                                          "events": digest_rows,
                                          "checkpoints": checkpoint_state}
        report_body["report_sha256"] = hashlib.sha256(json.dumps(
            report_body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        return report_body

    def snapshot(self, account_id: str, *, as_of: str | None = None) -> dict[str, Any]:
        """Project cash, positions and unresolved legacy rows; no values are backfilled or inferred."""
        events = self.events(account_id, as_of=as_of)
        resolved_unresolved_ids = _resolved_legacy_event_ids(events)
        cash: dict[str, Decimal] = {}
        receivables: dict[tuple[str, str], Decimal] = {}
        positions: dict[tuple[str, str, str], _Position] = {}
        marks: dict[tuple[str, str], tuple[Decimal, str, str]] = {}
        unresolved: list[dict[str, object]] = []
        for event in events:
            currency = str(event["currency"])
            kind = EventKind(str(event["event_kind"]))
            if kind in {EventKind.CASH_FLOW, EventKind.CASH_DISTRIBUTION, EventKind.FEE}:
                cash[currency] = cash.get(currency, Decimal(0)) + Decimal(str(event["cash_delta"]))
                continue
            if kind is EventKind.CASH_RECEIVABLE:
                metadata = event["metadata"]
                if not isinstance(metadata, dict):
                    raise CanonicalLedgerError("cash receivable metadata must be an object")
                receivable_key = (currency, str(metadata["receivable_id"]))
                amount = Decimal(str(metadata["amount"]))
                if metadata["action"] == "RECOGNIZE":
                    if receivable_key in receivables:
                        raise CanonicalLedgerError("cash receivable was recognized more than once")
                    receivables[receivable_key] = amount
                    cash[currency] = cash.get(currency, Decimal(0)) - amount
                else:
                    outstanding = receivables.get(receivable_key, Decimal(0))
                    if outstanding <= 0 or amount > outstanding:
                        raise CanonicalLedgerError("cash receivable settlement exceeds an outstanding claim")
                    receivables[receivable_key] = outstanding - amount
                    cash[currency] = cash.get(currency, Decimal(0)) + amount
                continue
            if kind is EventKind.UNRESOLVED_POSITION:
                if str(event["source_event_id"]) not in resolved_unresolved_ids:
                    unresolved.append(event)
                continue
            instrument = str(event["instrument_id"])
            asset_class = str(event["asset_class"])
            if kind is EventKind.MARK:
                mark_key = (asset_class, instrument)
                mark_value = (Decimal(str(event["price"])), str(event["occurred_at"]), currency)
                previous_mark = marks.get(mark_key)
                if previous_mark is not None and previous_mark[2] != currency:
                    raise CanonicalLedgerError("one instrument mark cannot mix currencies")
                marks[mark_key] = mark_value
                continue
            if kind is EventKind.POSITION_ADJUSTMENT:
                identity = (str(event["asset_class"]), str(event["instrument_id"]))
                matched = [pos for key, pos in positions.items()
                           if key[:2] == identity and pos.quantity != 0]
                if not matched:
                    raise CanonicalLedgerError("split adjustment requires an existing open position")
                ratio = Decimal(str(event["quantity"]))
                for pos in matched:
                    pos.quantity *= ratio
                    pos.average_cost /= ratio
                # A pre-action mark is no longer an observed comparable price. Wait for a
                # post-action quote/mark instead of manufacturing one from the split ratio.
                marks.pop(identity, None)
                continue
            sleeve = str(event["sleeve_id"])
            key = (asset_class, instrument, sleeve)
            multiplier_value = Decimal(str(event["multiplier"]))
            pos = positions.setdefault(key, _Position(asset_class, instrument, Decimal(0), Decimal(0),
                                                       Decimal(0), None, None, currency, multiplier_value, {sleeve}))
            if pos.currency != currency:
                raise CanonicalLedgerError("one instrument position cannot mix currencies")
            if kind in {EventKind.FILL, EventKind.EXPIRY_SETTLEMENT} and pos.multiplier != multiplier_value:
                raise CanonicalLedgerError("one instrument position cannot mix contract multipliers")
            pos.sleeves.add(sleeve)
            quantity = Decimal(str(event["quantity"]))
            price = Decimal(str(event["price"]))
            old_qty = pos.quantity
            old_cost = pos.average_cost
            action = event.get("position_action")
            explicit_action = action is not None
            if action is None:
                action = str(event["side"])  # v1 source-event compatibility
            if explicit_action:
                if action == "SELL_SHORT" and old_qty > 0:
                    raise CanonicalLedgerError("SELL_SHORT cannot increase or cross an open long position")
                if action == "BUY_TO_COVER" and (old_qty >= 0 or quantity > abs(old_qty)):
                    raise CanonicalLedgerError("BUY_TO_COVER must not exceed an existing short position")
                if action == "SELL" and (old_qty <= 0 or quantity > old_qty):
                    raise CanonicalLedgerError("SELL must close no more than an existing long position")
                if action == "BUY" and old_qty < 0:
                    raise CanonicalLedgerError("BUY cannot cover an existing short; use BUY_TO_COVER")
            signed = quantity if action in {"BUY", "BUY_TO_COVER"} else -quantity
            new_qty = old_qty + signed
            # Futures are margined contracts: notional is never exchanged on entry or
            # close. Variation-margin cash must arrive as its own sourced cash event.
            if asset_class != AssetClass.FUTURE.value:
                cash[currency] = cash.get(currency, Decimal(0)) - signed * price * multiplier_value
            if old_qty == 0 or old_qty * signed > 0:
                pos.average_cost = ((abs(old_qty) * old_cost + abs(signed) * price) / abs(new_qty)
                                    if new_qty else Decimal(0))
            else:
                closed = min(abs(old_qty), abs(signed))
                direction = Decimal(1) if old_qty > 0 else Decimal(-1)
                pos.realized_pnl += closed * (price - old_cost) * direction * multiplier_value
                if new_qty == 0:
                    pos.average_cost = Decimal(0)
                elif old_qty * new_qty < 0:
                    pos.average_cost = price
            pos.quantity = new_qty
        rendered_positions = []
        for pos in positions.values():
            mark = marks.get((pos.asset_class, pos.instrument_id))
            pos.mark, pos.mark_at = (mark[0], mark[1]) if mark is not None else (None, None)
            if mark is not None and mark[2] != pos.currency:
                raise CanonicalLedgerError("instrument mark currency differs from position currency")
            rendered_positions.append({
                "asset_class": pos.asset_class, "instrument_id": pos.instrument_id,
                "sleeve_id": next(iter(pos.sleeves)),
                "quantity": pos.quantity, "average_cost": pos.average_cost,
                "realized_pnl": pos.realized_pnl, "mark": pos.mark, "mark_at": pos.mark_at,
                "currency": pos.currency, "multiplier": pos.multiplier,
                "unrealized_pnl": ((pos.mark - pos.average_cost) * pos.quantity * pos.multiplier
                                   if pos.mark is not None else None),
                "sleeves": sorted(pos.sleeves),
            })
        consolidated: dict[tuple[str, str], list[dict[str, object]]] = {}
        for position in rendered_positions:
            consolidated.setdefault((str(position["asset_class"]), str(position["instrument_id"])), []).append(position)
        consolidated_positions = []
        for (asset_class, instrument), rows in sorted(consolidated.items()):
            quantities = [Decimal(str(row["quantity"])) for row in rows]
            open_rows = [row for row in rows if Decimal(str(row["quantity"])) != 0]
            same_direction = not open_rows or all(q > 0 for q in quantities if q) or all(q < 0 for q in quantities if q)
            gross_quantity = sum((abs(q) for q in quantities), Decimal(0))
            net_quantity = sum(quantities, Decimal(0))
            basis = (sum((abs(Decimal(str(row["quantity"]))) * Decimal(str(row["average_cost"]))
                          for row in open_rows), Decimal(0)) / gross_quantity
                     if open_rows and same_direction and gross_quantity else None)
            marks_for_rows = {row["mark"] for row in open_rows}
            consolidated_positions.append({
                "asset_class": asset_class, "instrument_id": instrument, "quantity": net_quantity,
                "gross_abs_quantity": gross_quantity, "average_cost": basis,
                "realized_pnl": sum((Decimal(str(row["realized_pnl"])) for row in rows), Decimal(0)),
                "unrealized_pnl": (sum((Decimal(str(row["unrealized_pnl"])) for row in open_rows), Decimal(0))
                                    if open_rows and all(row["unrealized_pnl"] is not None for row in open_rows)
                                    else (Decimal(0) if not open_rows else None)),
                "mark": next(iter(marks_for_rows)) if len(marks_for_rows) == 1 else None,
                "sleeves": sorted({str(row["sleeve_id"]) for row in rows}),
                "currency": rows[0]["currency"],
            })
        has_opening_balance = any(_is_opening_balance(event) for event in events)
        projection_complete = not unresolved and all(
            p["mark"] is not None or p["quantity"] == 0 for p in rendered_positions
        )
        pnl_promotion_blockers: list[str] = []
        if unresolved:
            pnl_promotion_blockers.append("UNRESOLVED_LEGACY_POSITIONS")
        if not projection_complete:
            pnl_promotion_blockers.append("INCOMPLETE_POSITION_PROJECTION")
        if not has_opening_balance:
            pnl_promotion_blockers.append("OPENING_BALANCE_MISSING")
        return {"account_id": account_id, "as_of": as_of, "cash": cash,
                "cash_receivables": [
                    {"currency": currency, "receivable_id": receivable_id, "amount": amount}
                    for (currency, receivable_id), amount in sorted(receivables.items()) if amount
                ],
                "opening_balance_supplied": has_opening_balance,
                "cash_scope": "COMPLETE_WITH_OPENING_BALANCE" if has_opening_balance
                else "NET_EVENT_FLOWS_ONLY_NO_OPENING_BALANCE",
                "positions": sorted(rendered_positions, key=lambda p: (str(p["asset_class"]), str(p["instrument_id"]))),
                "consolidated_positions": consolidated_positions,
                "unresolved_positions": unresolved,
                "projection_complete": projection_complete,
                "pnl_promotion_gate": {
                    "status": "BLOCKED" if pnl_promotion_blockers else "ELIGIBLE_FOR_REVIEW",
                    "blockers": pnl_promotion_blockers,
                    "note": "ELIGIBLE_FOR_REVIEW is not a profitability claim or automatic strategy promotion.",
                }}


__all__ = ["AssetClass", "CanonicalLedgerError", "CanonicalPortfolioLedger", "EventKind", "PortfolioEvent"]
