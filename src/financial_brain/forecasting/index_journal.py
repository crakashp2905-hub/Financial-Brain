"""Append-only forecast-issued journal for completed 15-minute index intervals."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal, Mapping
from zoneinfo import ZoneInfo

from .index_15m import check_probabilities

IST = ZoneInfo("Asia/Kolkata")
IssueStatus = Literal["ISSUED", "ABSTAINED", "MISSED"]
CLASSES = ("UP", "DOWN", "FLAT")

SCHEMA = """
CREATE TABLE IF NOT EXISTS forecast_issues (
    issue_id TEXT PRIMARY KEY,
    forecast_id TEXT UNIQUE,
    session_date TEXT NOT NULL,
    interval_end TEXT NOT NULL,
    decision_at TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    model_sha256 TEXT NOT NULL,
    feature_manifest_sha256 TEXT NOT NULL,
    index_id TEXT NOT NULL DEFAULT 'UNKNOWN_LEGACY',
    bar_cutoff_at TEXT NOT NULL DEFAULT '',
    data_source_at TEXT,
    strategy_config_sha256 TEXT NOT NULL DEFAULT '0000000000000000000000000000000000000000000000000000000000000000',
    option_quote_snapshot_json TEXT NOT NULL DEFAULT '{"status":"UNKNOWN_LEGACY"}',
    expected_cost_bps REAL,
    paper_eligible INTEGER NOT NULL DEFAULT 0 CHECK (paper_eligible IN (0,1)),
    paper_eligibility_reason TEXT DEFAULT 'legacy_record_missing_decision_evidence',
    status TEXT NOT NULL,
    probabilities_json TEXT,
    source_observed_at TEXT,
    source_available_at TEXT,
    quote_age_ms INTEGER,
    max_quote_age_ms INTEGER NOT NULL,
    abstention_or_miss_reason TEXT,
    payload_sha256 TEXT NOT NULL,
    CHECK (status IN ('ISSUED','ABSTAINED','MISSED'))
);
CREATE TRIGGER IF NOT EXISTS forecast_issues_no_update
BEFORE UPDATE ON forecast_issues BEGIN SELECT RAISE(ABORT, 'forecast issue journal is append-only'); END;
CREATE TRIGGER IF NOT EXISTS forecast_issues_no_delete
BEFORE DELETE ON forecast_issues BEGIN SELECT RAISE(ABORT, 'forecast issue journal is append-only'); END;
"""


class ForecastJournalError(ValueError):
    """Invalid or conflicting forecast-issued journal record."""


def _aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ForecastJournalError(f"{field} must be timezone-aware")
    return value


def _sha(value: str, field: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise ForecastJournalError(f"{field} must be lowercase SHA-256")


@dataclass(frozen=True)
class ForecastIssue:
    session_date: date
    interval_end: datetime
    decision_at: datetime
    issued_at: datetime
    model_sha256: str
    feature_manifest_sha256: str
    index_id: str
    bar_cutoff_at: datetime
    data_source_at: datetime
    strategy_config_sha256: str
    option_quote_snapshot: Mapping[str, Any]
    expected_cost_bps: float
    paper_eligible: bool
    paper_eligibility_reason: str | None
    status: IssueStatus
    probabilities: dict[str, float] | None
    source_observed_at: datetime | None
    source_available_at: datetime | None
    max_quote_age_ms: int
    abstention_or_miss_reason: str | None = None

    def normalized(self) -> dict:
        interval_end = _aware(self.interval_end, "interval_end")
        decision = _aware(self.decision_at, "decision_at")
        issued = _aware(self.issued_at, "issued_at")
        if interval_end.astimezone(IST).date() != self.session_date:
            raise ForecastJournalError("interval end must match the IST session date")
        if interval_end > decision or decision > issued:
            raise ForecastJournalError("interval, decision and issue clocks are not chronological")
        _sha(self.model_sha256, "model_sha256")
        _sha(self.feature_manifest_sha256, "feature_manifest_sha256")
        _sha(self.strategy_config_sha256, "strategy_config_sha256")
        if not isinstance(self.index_id, str) or not self.index_id.strip():
            raise ForecastJournalError("index identity is required")
        bar_cutoff = _aware(self.bar_cutoff_at, "bar_cutoff_at")
        source_time = _aware(self.data_source_at, "data_source_at")
        if bar_cutoff != interval_end:
            raise ForecastJournalError("bar cutoff must identify the completed forecast interval")
        if source_time > bar_cutoff:
            raise ForecastJournalError("source data timestamp cannot follow the forecast bar cutoff")
        if (isinstance(self.expected_cost_bps, bool) or not isinstance(self.expected_cost_bps, (int, float))
                or not math.isfinite(self.expected_cost_bps) or self.expected_cost_bps < 0):
            raise ForecastJournalError("expected transaction cost must be finite and nonnegative")
        if type(self.paper_eligible) is not bool:
            raise ForecastJournalError("paper eligibility must be explicit boolean evidence")
        if not isinstance(self.option_quote_snapshot, Mapping):
            raise ForecastJournalError("an option quote snapshot or explicit unavailability record is required")
        snapshot = dict(self.option_quote_snapshot)
        snapshot_status = snapshot.get("status")
        if snapshot_status not in {"OBSERVED", "UNAVAILABLE", "NO_CONTRACT", "STALE", "UNKNOWN"}:
            raise ForecastJournalError("option quote snapshot must state its evidence status")
        # Round trip through strict JSON so mutable/custom objects and NaN cannot enter the
        # content-addressed event or change its serialized meaning after validation.
        try:
            snapshot = json.loads(json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                                             allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ForecastJournalError("option quote snapshot must be finite canonical JSON") from exc
        if snapshot_status == "OBSERVED":
            _sha(snapshot.get("source_snapshot_sha256", ""), "option quote source snapshot hash")
            try:
                bid = float(snapshot["bid"])
                ask = float(snapshot["ask"])
                bid_depth = float(snapshot["bid_depth"])
                ask_depth = float(snapshot["ask_depth"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ForecastJournalError("observed option quote requires bid/ask and displayed depth") from exc
            if (not all(math.isfinite(value) for value in (bid, ask, bid_depth, ask_depth))
                    or bid < 0 or ask <= 0 or ask < bid or bid_depth < 0 or ask_depth < 0):
                raise ForecastJournalError("observed option quote values and depth are invalid")
            parsed_clocks = []
            for field in ("observed_at", "available_at"):
                value = snapshot.get(field)
                if not isinstance(value, str):
                    raise ForecastJournalError(f"observed option quote requires {field}")
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError as exc:
                    raise ForecastJournalError(f"option quote {field} must be ISO timestamp") from exc
                if parsed.tzinfo is None or parsed.utcoffset() is None or parsed > decision:
                    raise ForecastJournalError(f"option quote {field} must be timezone-aware and available by decision")
                parsed_clocks.append(parsed)
            if parsed_clocks[0] > parsed_clocks[1]:
                raise ForecastJournalError("option quote must be observed no later than availability")
            option_age_ms = int((decision - parsed_clocks[1]).total_seconds() * 1000)
            if option_age_ms > self.max_quote_age_ms and self.paper_eligible:
                raise ForecastJournalError("stale option quote cannot be paper eligible")
        if self.paper_eligible:
            if snapshot_status != "OBSERVED" or self.status != "ISSUED":
                raise ForecastJournalError("paper eligibility requires an issued forecast and observed option quote")
            if self.paper_eligibility_reason is not None:
                raise ForecastJournalError("eligible forecasts cannot carry a refusal reason")
        elif not (isinstance(self.paper_eligibility_reason, str)
                  and self.paper_eligibility_reason.strip()):
            raise ForecastJournalError("ineligible forecast requires an explicit reason")
        if type(self.max_quote_age_ms) is not int or self.max_quote_age_ms < 0:
            raise ForecastJournalError("maximum quote age must be a nonnegative integer")
        if self.status not in ("ISSUED", "ABSTAINED", "MISSED"):
            raise ForecastJournalError("unsupported forecast issue status")
        if self.status == "MISSED":
            if self.probabilities is not None or not self.abstention_or_miss_reason:
                raise ForecastJournalError("missed intervals need a reason and no probabilities")
        else:
            if self.probabilities is None:
                raise ForecastJournalError("issued and abstained rows require probabilities")
            check_probabilities(self.probabilities)
            if self.status == "ABSTAINED" and not self.abstention_or_miss_reason:
                raise ForecastJournalError("abstentions need a reason")
        if (self.source_observed_at is None) != (self.source_available_at is None):
            raise ForecastJournalError("source observation and availability clocks must be paired")
        observed = available = None
        age_ms = None
        if self.source_observed_at is not None and self.source_available_at is not None:
            observed = _aware(self.source_observed_at, "source_observed_at")
            available = _aware(self.source_available_at, "source_available_at")
            if observed > available or available > decision:
                raise ForecastJournalError("source clocks must be observed <= available <= decision")
            age_ms = int((decision - available).total_seconds() * 1000)
            if age_ms > self.max_quote_age_ms and self.status == "ISSUED":
                raise ForecastJournalError("stale quote cannot be recorded as an issued forecast")
        elif self.status == "ISSUED":
            raise ForecastJournalError("issued forecasts require observed quote freshness evidence")

        probabilities = ({name: float(self.probabilities[name]) for name in CLASSES}
                         if self.probabilities is not None else None)
        payload = {
            "session_date": self.session_date.isoformat(),
            "interval_end": interval_end.isoformat(), "decision_at": decision.isoformat(),
            "issued_at": issued.isoformat(), "model_sha256": self.model_sha256,
            "feature_manifest_sha256": self.feature_manifest_sha256,
            "forecast_id": hashlib.sha256(("|".join((self.index_id.strip(),
                self.session_date.isoformat(), interval_end.isoformat(), self.model_sha256,
                self.strategy_config_sha256))).encode()).hexdigest(),
            "index_id": self.index_id.strip(), "bar_cutoff_at": bar_cutoff.isoformat(),
            "data_source_at": source_time.isoformat(),
            "strategy_config_sha256": self.strategy_config_sha256,
            "option_quote_snapshot": snapshot,
            "expected_cost_bps": float(self.expected_cost_bps),
            "paper_eligible": self.paper_eligible,
            "paper_eligibility_reason": self.paper_eligibility_reason,
            "status": self.status, "probabilities": probabilities,
            "source_observed_at": observed.isoformat() if observed else None,
            "source_available_at": available.isoformat() if available else None,
            "quote_age_ms": age_ms, "max_quote_age_ms": self.max_quote_age_ms,
            "reason": self.abstention_or_miss_reason,
        }
        return payload


def connect(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # Forward-compatible schema migration for journals created before the full decision
    # evidence contract. Legacy rows remain explicitly unknown/ineligible; never fabricate
    # missing clocks, quotes, costs or permission decisions from their old forecast fields.
    existing = {row["name"] for row in con.execute("PRAGMA table_info(forecast_issues)")}
    migrations = {
        "forecast_id": "TEXT",
        "index_id": "TEXT NOT NULL DEFAULT 'UNKNOWN_LEGACY'",
        "bar_cutoff_at": "TEXT NOT NULL DEFAULT ''",
        "data_source_at": "TEXT",
        "strategy_config_sha256": "TEXT NOT NULL DEFAULT '" + "0" * 64 + "'",
        "option_quote_snapshot_json": "TEXT NOT NULL DEFAULT '{\"status\":\"UNKNOWN_LEGACY\"}'",
        "expected_cost_bps": "REAL",
        "paper_eligible": "INTEGER NOT NULL DEFAULT 0",
        "paper_eligibility_reason": "TEXT DEFAULT 'legacy_record_missing_decision_evidence'",
    }
    for name, declaration in migrations.items():
        if name not in existing:
            con.execute(f"ALTER TABLE forecast_issues ADD COLUMN {name} {declaration}")
    return con


def append_issue(con: sqlite3.Connection, issue: ForecastIssue) -> dict[str, str | bool]:
    payload = issue.normalized()
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    payload_hash = hashlib.sha256(canonical.encode()).hexdigest()
    issue_id = payload["forecast_id"]
    probabilities = payload["probabilities"]
    values = (issue_id, issue_id, payload["session_date"], payload["interval_end"], payload["decision_at"],
              payload["issued_at"], issue.model_sha256, issue.feature_manifest_sha256,
              payload["index_id"], payload["bar_cutoff_at"], payload["data_source_at"],
              payload["strategy_config_sha256"],
              json.dumps(payload["option_quote_snapshot"], sort_keys=True, separators=(",", ":")),
              payload["expected_cost_bps"], int(payload["paper_eligible"]),
              payload["paper_eligibility_reason"],
              issue.status, json.dumps(probabilities, sort_keys=True) if probabilities is not None else None,
              payload["source_observed_at"], payload["source_available_at"], payload["quote_age_ms"],
              issue.max_quote_age_ms,
              issue.abstention_or_miss_reason, payload_hash)
    existed = con.execute("SELECT payload_sha256 FROM forecast_issues WHERE issue_id = ?",
                          [issue_id]).fetchone()
    with con:
        con.execute("""INSERT INTO forecast_issues
                      (issue_id,forecast_id,session_date,interval_end,decision_at,issued_at,model_sha256,
                       feature_manifest_sha256,index_id,bar_cutoff_at,data_source_at,
                       strategy_config_sha256,option_quote_snapshot_json,expected_cost_bps,
                       paper_eligible,paper_eligibility_reason,status,probabilities_json,
                       source_observed_at,source_available_at,quote_age_ms,max_quote_age_ms,
                       abstention_or_miss_reason,payload_sha256)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(issue_id) DO NOTHING""", values)
        stored = con.execute("SELECT payload_sha256 FROM forecast_issues WHERE issue_id = ?",
                             [issue_id]).fetchone()
        if stored is None or stored["payload_sha256"] != payload_hash:
            raise ForecastJournalError("conflicting replay for forecast interval/model")
    return {"issue_id": issue_id, "forecast_id": issue_id, "payload_sha256": payload_hash,
            "idempotent_retry": existed is not None}


def expected_session_intervals(day: date) -> tuple[datetime, ...]:
    """Regular NSE 15-minute interval ends; special sessions need an explicit calendar override."""
    start = datetime.combine(day, time(9, 30), tzinfo=IST)
    return tuple(start + timedelta(minutes=15 * index) for index in range(25))


def missing_intervals(con: sqlite3.Connection, day: date,
                      expected: tuple[datetime, ...] | None = None) -> list[str]:
    schedule = expected or expected_session_intervals(day)
    recorded = {row[0] for row in con.execute(
        "SELECT DISTINCT interval_end FROM forecast_issues WHERE session_date = ?", [day.isoformat()])}
    return [interval.isoformat() for interval in schedule if interval.isoformat() not in recorded]
