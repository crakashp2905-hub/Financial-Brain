"""Aligned-capital champion/challenger comparison with after-cost family-wise inference (FE-0127)."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, cast

import numpy as np


class ChampionComparisonError(ValueError):
    """Comparison cohort is incomplete, unaligned or lacks cost provenance."""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256(value: object, field: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ChampionComparisonError(f"{field} must be a lowercase SHA-256")
    return value


@dataclass(frozen=True)
class ChampionReplacementProtocol:
    """Frozen statistical decision rule registered before the cohort starts."""

    protocol_id: str
    champion_id: str
    challenger_ids: tuple[str, ...]
    expected_sessions: tuple[date, ...]
    first_eligible_at_utc: datetime
    cost_schedule_sha256: str
    refusal_rules_sha256: str
    criterion: str
    margin: float
    expected_block_length: float
    resamples: int
    seed: int
    minimum_sessions: int
    confidence_level: float = 0.95

    def __post_init__(self) -> None:
        for name in ("protocol_id", "champion_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or value.strip() != value:
                raise ChampionComparisonError(f"{name} is required")
        if (not isinstance(self.challenger_ids, tuple) or not self.challenger_ids
                or any(not isinstance(value, str) or not value.strip() for value in self.challenger_ids)
                or len(set(self.challenger_ids)) != len(self.challenger_ids)
                or self.champion_id in self.challenger_ids):
            raise ChampionComparisonError("protocol challenger family must be unique and distinct from champion")
        if (not isinstance(self.expected_sessions, tuple) or len(self.expected_sessions) < 2
                or tuple(sorted(set(self.expected_sessions))) != self.expected_sessions):
            raise ChampionComparisonError("protocol sessions must be unique and chronological")
        if (not isinstance(self.first_eligible_at_utc, datetime)
                or self.first_eligible_at_utc.tzinfo is None
                or self.first_eligible_at_utc.utcoffset() is None):
            raise ChampionComparisonError("protocol first eligible time must be timezone-aware")
        if self.first_eligible_at_utc.astimezone(timezone.utc).date() != self.expected_sessions[0]:
            raise ChampionComparisonError("protocol first eligible time must belong to its first session")
        _sha256(self.cost_schedule_sha256, "protocol cost schedule")
        _sha256(self.refusal_rules_sha256, "protocol refusal rules")
        if self.criterion not in {"SUPERIORITY", "NON_INFERIORITY"}:
            raise ChampionComparisonError("criterion must be SUPERIORITY or NON_INFERIORITY")
        if not math.isfinite(self.margin) or self.margin < 0:
            raise ChampionComparisonError("replacement margin must be finite and non-negative")
        if (not math.isfinite(self.expected_block_length) or self.expected_block_length < 1
                or self.expected_block_length > len(self.expected_sessions)):
            raise ChampionComparisonError("protocol block length must be within the frozen cohort")
        if type(self.resamples) is not int or self.resamples < 200:
            raise ChampionComparisonError("protocol requires at least 200 bootstrap resamples")
        if type(self.seed) is not int:
            raise ChampionComparisonError("protocol seed must be an integer")
        if type(self.minimum_sessions) is not int or self.minimum_sessions < 2:
            raise ChampionComparisonError("protocol minimum sessions must be at least two")
        if not math.isfinite(self.confidence_level) or not 0.90 <= self.confidence_level < 1:
            raise ChampionComparisonError("confidence level must be in [0.90, 1)")
        object.__setattr__(self, "margin", float(self.margin))
        object.__setattr__(self, "expected_block_length", float(self.expected_block_length))
        object.__setattr__(self, "confidence_level", float(self.confidence_level))

    def body(self) -> dict[str, object]:
        return {
            "protocol_id": self.protocol_id,
            "champion_id": self.champion_id,
            "challenger_ids": list(sorted(self.challenger_ids)),
            "expected_sessions": [item.isoformat() for item in self.expected_sessions],
            "first_eligible_at_utc": self.first_eligible_at_utc.astimezone(timezone.utc).isoformat(),
            "cost_schedule_sha256": self.cost_schedule_sha256,
            "refusal_rules_sha256": self.refusal_rules_sha256,
            "criterion": self.criterion,
            "margin": self.margin,
            "expected_block_length": self.expected_block_length,
            "resamples": self.resamples,
            "seed": self.seed,
            "minimum_sessions": self.minimum_sessions,
            "confidence_level": self.confidence_level,
        }

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical(self.body()).encode("utf-8")).hexdigest()

    @classmethod
    def from_body(cls, body: dict[str, object]) -> ChampionReplacementProtocol:
        try:
            first = datetime.fromisoformat(str(body["first_eligible_at_utc"]))
            challenger_values = body["challenger_ids"]
            session_values = body["expected_sessions"]
            if not isinstance(challenger_values, list) or not isinstance(session_values, list):
                raise ValueError("protocol ID lists are malformed")
            return cls(
                protocol_id=str(body["protocol_id"]), champion_id=str(body["champion_id"]),
                challenger_ids=tuple(str(value) for value in challenger_values),
                expected_sessions=tuple(date.fromisoformat(str(value)) for value in session_values),
                first_eligible_at_utc=first,
                cost_schedule_sha256=str(body["cost_schedule_sha256"]),
                refusal_rules_sha256=str(body["refusal_rules_sha256"]),
                criterion=str(body["criterion"]), margin=float(cast(float, body["margin"])),
                expected_block_length=float(cast(float, body["expected_block_length"])),
                resamples=int(cast(int, body["resamples"])), seed=int(cast(int, body["seed"])),
                minimum_sessions=int(cast(int, body["minimum_sessions"])),
                confidence_level=float(cast(float, body["confidence_level"])),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ChampionComparisonError("stored replacement protocol is malformed") from exc


@dataclass(frozen=True)
class ChampionProtocolReceipt:
    protocol: ChampionReplacementProtocol
    registered_at_utc: datetime
    receipt_sha256: str


class ChampionReplacementProtocolStore:
    """Append-only local receipt store for preregistered replacement protocols."""

    def __init__(self, path: Path, *, clock=None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._con = sqlite3.connect(str(self.path))
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=FULL")
        self._con.execute("""CREATE TABLE IF NOT EXISTS champion_replacement_protocols (
            sequence INTEGER PRIMARY KEY, protocol_id TEXT UNIQUE NOT NULL,
            protocol_json TEXT NOT NULL, protocol_sha256 TEXT NOT NULL,
            registered_at_utc TEXT NOT NULL, previous_receipt_sha256 TEXT NOT NULL,
            receipt_sha256 TEXT NOT NULL)""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS replacement_protocol_no_update
            BEFORE UPDATE ON champion_replacement_protocols BEGIN SELECT RAISE(ABORT,'protocols are append-only'); END""")
        self._con.execute("""CREATE TRIGGER IF NOT EXISTS replacement_protocol_no_delete
            BEFORE DELETE ON champion_replacement_protocols BEGIN SELECT RAISE(ABORT,'protocols are append-only'); END""")
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def register(self, protocol: ChampionReplacementProtocol) -> ChampionProtocolReceipt:
        if not isinstance(protocol, ChampionReplacementProtocol):
            raise ChampionComparisonError("typed champion replacement protocol is required")
        encoded = _canonical(protocol.body())
        digest = protocol.sha256
        self._con.execute("BEGIN IMMEDIATE")
        try:
            prior_row = self._con.execute(
                "SELECT protocol_json,protocol_sha256,registered_at_utc,receipt_sha256 "
                "FROM champion_replacement_protocols WHERE protocol_id=?", [protocol.protocol_id]
            ).fetchone()
            if prior_row is not None:
                if prior_row[0] != encoded or prior_row[1] != digest:
                    raise ChampionComparisonError("protocol ID is immutable and already has different terms")
                self._con.rollback()
                registered = datetime.fromisoformat(str(prior_row[2]))
                return ChampionProtocolReceipt(protocol, registered, str(prior_row[3]))
            registered = self._clock()
            if (not isinstance(registered, datetime) or registered.tzinfo is None
                    or registered.utcoffset() is None):
                raise ChampionComparisonError("protocol store clock must return an aware timestamp")
            registered = registered.astimezone(timezone.utc)
            first = protocol.first_eligible_at_utc.astimezone(timezone.utc)
            if registered >= first:
                raise ChampionComparisonError("replacement protocol must be registered before the cohort starts")
            previous_row = self._con.execute(
                "SELECT receipt_sha256 FROM champion_replacement_protocols ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous = str(previous_row[0]) if previous_row else "0" * 64
            stamp = registered.isoformat().replace("+00:00", "Z")
            receipt_body = {"protocol_id": protocol.protocol_id, "protocol_sha256": digest,
                            "registered_at_utc": stamp, "previous_receipt_sha256": previous}
            receipt = hashlib.sha256(_canonical(receipt_body).encode("utf-8")).hexdigest()
            sequence = int(self._con.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM champion_replacement_protocols"
            ).fetchone()[0])
            self._con.execute("INSERT INTO champion_replacement_protocols VALUES (?,?,?,?,?,?,?)",
                              [sequence, protocol.protocol_id, encoded, digest, stamp, previous, receipt])
            self._con.commit()
            return ChampionProtocolReceipt(protocol, registered, receipt)
        except BaseException:
            self._con.rollback()
            raise

    def get(self, protocol_id: str) -> ChampionProtocolReceipt:
        if not self.verify():
            raise ChampionComparisonError("replacement protocol ledger integrity check failed")
        row = self._con.execute(
            "SELECT protocol_json,protocol_sha256,registered_at_utc,receipt_sha256 "
            "FROM champion_replacement_protocols WHERE protocol_id=?", [protocol_id]
        ).fetchone()
        if row is None:
            raise ChampionComparisonError("preregistered replacement protocol is missing")
        body = json.loads(row[0])
        protocol = ChampionReplacementProtocol.from_body(body)
        if _canonical(protocol.body()) != row[0] or protocol.sha256 != row[1]:
            raise ChampionComparisonError("stored replacement protocol content hash is invalid")
        return ChampionProtocolReceipt(protocol, datetime.fromisoformat(str(row[2]).replace("Z", "+00:00")),
                                       str(row[3]))

    def verify(self) -> bool:
        previous = "0" * 64
        rows = self._con.execute(
            "SELECT sequence,protocol_id,protocol_json,protocol_sha256,registered_at_utc,"
            "previous_receipt_sha256,receipt_sha256 FROM champion_replacement_protocols ORDER BY sequence"
        ).fetchall()
        for expected, (sequence, protocol_id, encoded, digest, registered, prior, receipt) in enumerate(rows, 1):
            if sequence != expected or prior != previous:
                return False
            try:
                body = json.loads(encoded)
                protocol = ChampionReplacementProtocol.from_body(body)
                registered_at = datetime.fromisoformat(str(registered).replace("Z", "+00:00"))
            except (TypeError, ValueError, json.JSONDecodeError, ChampionComparisonError):
                return False
            expected_receipt = hashlib.sha256(_canonical({
                "protocol_id": protocol_id, "protocol_sha256": digest,
                "registered_at_utc": registered, "previous_receipt_sha256": prior,
            }).encode("utf-8")).hexdigest()
            if (protocol.protocol_id != protocol_id or _canonical(protocol.body()) != encoded
                    or protocol.sha256 != digest or registered_at >= protocol.first_eligible_at_utc
                    or expected_receipt != receipt):
                return False
            previous = str(receipt)
        return True


@dataclass(frozen=True)
class CostedPnl:
    allocated_capital: float
    gross_pnl: float | None
    slippage: float | None
    fees: float | None
    taxes: float | None
    impact: float | None
    financing: float | None
    other_costs: float | None
    ledger_source_sha256: str
    cost_schedule_sha256: str
    market_snapshot_sha256: str
    refusal_rules_sha256: str
    outcome_status: str = "CLOSED"
    mark_source_sha256: str | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.allocated_capital) or self.allocated_capital <= 0:
            raise ChampionComparisonError("allocated capital must be positive")
        if (not isinstance(self.outcome_status, str)
                or self.outcome_status not in {"CLOSED", "CASH", "MARKED_OPEN", "UNRESOLVED"}):
            raise ChampionComparisonError("outcome status must be CLOSED, CASH, MARKED_OPEN, or UNRESOLVED")
        amounts = (self.gross_pnl, self.slippage, self.fees, self.taxes,
                   self.impact, self.financing, self.other_costs)
        if self.outcome_status == "UNRESOLVED":
            if any(value is not None for value in amounts) or self.mark_source_sha256 is not None:
                raise ChampionComparisonError("unresolved outcomes cannot carry invented P&L or mark evidence")
        else:
            if any(value is None or not math.isfinite(value) for value in amounts):
                raise ChampionComparisonError("resolved P&L and cost components must be finite")
            if any(value < 0 for value in amounts[1:] if value is not None):
                raise ChampionComparisonError("cost components must be non-negative")
        if self.outcome_status == "CASH" and any(value != 0 for value in amounts if value is not None):
            raise ChampionComparisonError("cash sessions must record zero P&L and costs")
        if self.outcome_status == "MARKED_OPEN":
            if (not isinstance(self.mark_source_sha256, str) or len(self.mark_source_sha256) != 64
                    or any(char not in "0123456789abcdef" for char in self.mark_source_sha256)):
                raise ChampionComparisonError("open positions require a mark source SHA-256")
        elif self.mark_source_sha256 is not None:
            raise ChampionComparisonError("mark source is only valid for marked-open positions")
        for name, digest in (("ledger", self.ledger_source_sha256),
                             ("cost schedule", self.cost_schedule_sha256),
                             ("market snapshot", self.market_snapshot_sha256),
                             ("refusal rules", self.refusal_rules_sha256)):
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)):
                raise ChampionComparisonError(f"{name} source must carry lowercase SHA-256")

    @property
    def net_pnl(self) -> float | None:
        if self.outcome_status == "UNRESOLVED":
            return None
        assert self.gross_pnl is not None
        assert self.slippage is not None
        assert self.fees is not None
        assert self.taxes is not None
        assert self.impact is not None
        assert self.financing is not None
        assert self.other_costs is not None
        return (self.gross_pnl - self.slippage - self.fees - self.taxes - self.impact
                - self.financing - self.other_costs)

    @property
    def net_return(self) -> float | None:
        pnl = self.net_pnl
        return None if pnl is None else pnl / self.allocated_capital


@dataclass(frozen=True)
class ComparisonSession:
    session: date
    champion: CostedPnl
    challengers: Mapping[str, CostedPnl]


@dataclass(frozen=True)
class ChallengerResult:
    strategy_id: str
    mean_net_return: float | None
    mean_delta_vs_champion: float | None
    simultaneous_lower_bound: float | None


@dataclass(frozen=True)
class ChampionChallengerReport:
    protocol_id: str
    protocol_sha256: str
    protocol_receipt_sha256: str
    protocol_registered_at_utc: str
    first_eligible_at_utc: str
    replacement_criterion: str
    replacement_margin: float
    confidence_level: float
    champion_id: str
    challenger_ids: tuple[str, ...]
    sessions: int
    paired_sessions: int
    cash_session_counts: tuple[tuple[str, int], ...]
    unresolved_session_ids: tuple[str, ...]
    unresolved_by_strategy: tuple[tuple[str, int], ...]
    position_outcomes: tuple[tuple[str, str, str, str | None], ...]
    aligned_capital: bool
    candidate_results: tuple[ChallengerResult, ...]
    simultaneous_lower_bounds: tuple[tuple[str, float], ...]
    simultaneous_lower_critical_value: float | None
    observed_best_net_delta: float | None
    familywise_p_value: float | None
    null_critical_value: float | None
    expected_block_length: float
    resamples: int
    minimum_sessions_met: bool
    promotion_allowed: bool
    status: str
    market_snapshot_by_session: tuple[tuple[str, str], ...]
    refusal_rules_sha256: str
    cost_schedule_sha256: str
    report_hash: str


def compare_champion_to_frozen_family(*, champion_id: str,
                                      challenger_ids: tuple[str, ...],
                                      expected_sessions: tuple[date, ...],
                                      rows: tuple[ComparisonSession, ...],
                                      protocol_store: ChampionReplacementProtocolStore,
                                      protocol_id: str,
                                      expected_block_length: float,
                                      resamples: int = 5_000,
                                      seed: int = 0,
                                      minimum_sessions: int = 60) -> ChampionChallengerReport:
    """Test max challenger net-return improvement over a champion under paired block resampling.

    All strategies must have the exact same session denominator, allocated capital per
    session, and explicit itemized costs. Statistical signal is descriptive and never
    directly grants promotion.
    """
    if not champion_id.strip() or not challenger_ids or any(not item.strip() for item in challenger_ids):
        raise ChampionComparisonError("champion and frozen challenger IDs are required")
    if len(set(challenger_ids)) != len(challenger_ids) or champion_id in challenger_ids:
        raise ChampionComparisonError("candidate IDs must be unique and distinct from the champion")
    if len(expected_sessions) < 2 or tuple(sorted(set(expected_sessions))) != expected_sessions:
        raise ChampionComparisonError("expected sessions must be unique and chronological")
    if len(rows) != len(expected_sessions) or tuple(row.session for row in rows) != expected_sessions:
        raise ChampionComparisonError("comparison must include every expected session in order")
    if not isinstance(protocol_store, ChampionReplacementProtocolStore):
        raise ChampionComparisonError("durable preregistered replacement protocol store is required")
    receipt = protocol_store.get(protocol_id)
    protocol = receipt.protocol
    if (protocol.champion_id != champion_id
            or tuple(sorted(challenger_ids)) != tuple(sorted(protocol.challenger_ids))
            or protocol.expected_sessions != expected_sessions
            or protocol.expected_block_length != expected_block_length
            or protocol.resamples != resamples or protocol.seed != seed
            or protocol.minimum_sessions != minimum_sessions):
        raise ChampionComparisonError("comparison parameters differ from the preregistered protocol")
    if type(resamples) is not int or resamples < 200 or type(seed) is not int:
        raise ChampionComparisonError("at least 200 resamples and an integer seed are required")
    if type(minimum_sessions) is not int or minimum_sessions < 2:
        raise ChampionComparisonError("minimum_sessions must be at least two")
    if not math.isfinite(expected_block_length) or not 1 <= expected_block_length <= len(rows):
        raise ChampionComparisonError("expected block length must be between one and sample size")

    ordered_ids = tuple(sorted(challenger_ids))
    differences: list[list[float]] = []
    candidate_returns: dict[str, list[float | None]] = {candidate: [] for candidate in ordered_ids}
    capital_used: list[float] = []
    cost_hashes: set[str] = set()
    refusal_hashes: set[str] = set()
    market_snapshot_hashes: list[str] = []
    ledger_hashes: list[dict[str, object]] = []
    champion_series: list[float | None] = []
    challenger_series: dict[str, list[float | None]] = {candidate: [] for candidate in ordered_ids}
    unresolved_session_ids: list[str] = []
    unresolved_counts = {strategy_id: 0 for strategy_id in (champion_id, *ordered_ids)}
    cash_counts = {strategy_id: 0 for strategy_id in (champion_id, *ordered_ids)}
    position_outcomes: list[tuple[str, str, str, str | None]] = []
    for row in rows:
        if set(row.challengers) != set(ordered_ids):
            raise ChampionComparisonError("each session must cover the complete frozen challenger family")
        capital = row.champion.allocated_capital
        capital_used.append(capital)
        all_pnl = (row.champion, *row.challengers.values())
        pnl_by_strategy = {champion_id: row.champion,
                           **{candidate: row.challengers[candidate] for candidate in ordered_ids}}
        for strategy_id, pnl in pnl_by_strategy.items():
            position_outcomes.append((row.session.isoformat(), strategy_id,
                                      pnl.outcome_status, pnl.mark_source_sha256))
            if pnl.outcome_status == "UNRESOLVED":
                unresolved_counts[strategy_id] += 1
            elif pnl.outcome_status == "CASH":
                cash_counts[strategy_id] += 1
        session_snapshots = {pnl.market_snapshot_sha256 for pnl in all_pnl}
        if len(session_snapshots) != 1:
            raise ChampionComparisonError("all strategies must use the same market snapshot per session")
        market_snapshot_hashes.append(next(iter(session_snapshots)))
        session_refusal_hashes = {pnl.refusal_rules_sha256 for pnl in all_pnl}
        if len(session_refusal_hashes) != 1:
            raise ChampionComparisonError("all strategies must use identical refusal rules per session")
        refusal_hashes.update(session_refusal_hashes)
        session_cost_hashes = {pnl.cost_schedule_sha256 for pnl in all_pnl}
        if len(session_cost_hashes) != 1:
            raise ChampionComparisonError("all strategies must use the same cost schedule per session")
        cost_hashes.update(session_cost_hashes)
        ledger_hashes.append({"session": row.session.isoformat(),
                              "champion": row.champion.ledger_source_sha256,
                              **{candidate: row.challengers[candidate].ledger_source_sha256
                                 for candidate in ordered_ids}})
        for pnl in row.challengers.values():
            if pnl.allocated_capital != capital:
                raise ChampionComparisonError("champion and challengers must use equal capital each session")
        unresolved = any(pnl.net_return is None for pnl in all_pnl)
        if unresolved:
            unresolved_session_ids.append(row.session.isoformat())
            champion_series.append(None)
            for candidate in ordered_ids:
                candidate_returns[candidate].append(None)
                challenger_series[candidate].append(None)
            continue
        champion_return = row.champion.net_return
        assert champion_return is not None
        for candidate, pnl in row.challengers.items():
            candidate_return = pnl.net_return
            assert candidate_return is not None
            candidate_returns[candidate].append(candidate_return)
            challenger_series[candidate].append(candidate_return)
        champion_series.append(champion_return)
        row_differences: list[float] = []
        for candidate in ordered_ids:
            candidate_return = row.challengers[candidate].net_return
            assert candidate_return is not None
            row_differences.append(candidate_return - champion_return)
        differences.append(row_differences)

    if len(cost_hashes) != 1:
        raise ChampionComparisonError("comparison cohort must use one frozen cost schedule")
    if len(refusal_hashes) != 1:
        raise ChampionComparisonError("comparison cohort must use one frozen refusal-rules identity")
    if (next(iter(cost_hashes)) != protocol.cost_schedule_sha256
            or next(iter(refusal_hashes)) != protocol.refusal_rules_sha256):
        raise ChampionComparisonError("comparison cost or refusal identity differs from preregistration")

    paired_sessions = len(differences)
    means: np.ndarray | None = None
    observed_best: float | None = None
    p_value: float | None = None
    critical: float | None = None
    lower_critical: float | None = None
    lower_bounds: np.ndarray | None = None
    if paired_sessions >= 2 and expected_block_length <= paired_sessions:
        matrix = np.asarray(differences, dtype=float)
        means = matrix.mean(axis=0)
        observed_best = float(means.max())
        centered = matrix - means
        restart_probability = 1.0 / expected_block_length
        rng = np.random.default_rng(seed)
        maxima = np.empty(resamples, dtype=float)
        lower_maxima = np.empty(resamples, dtype=float)
        for sample_index in range(resamples):
            indices = np.empty(paired_sessions, dtype=np.int64)
            indices[0] = rng.integers(paired_sessions)
            for position in range(1, paired_sessions):
                indices[position] = (rng.integers(paired_sessions) if rng.random() < restart_probability
                                     else (indices[position - 1] + 1) % paired_sessions)
            errors = centered[indices, :].mean(axis=0)
            maxima[sample_index] = float(errors.max())
            lower_maxima[sample_index] = float((-errors).max())
        threshold = protocol.margin if protocol.criterion == "SUPERIORITY" else -protocol.margin
        p_value = float((1 + np.count_nonzero(maxima >= observed_best - threshold)) / (resamples + 1))
        critical = float(np.quantile(maxima, protocol.confidence_level))
        lower_critical = float(np.quantile(lower_maxima, protocol.confidence_level))
        lower_bounds = means - lower_critical
    results = tuple(ChallengerResult(candidate,
                                     (float(np.mean([value for value in candidate_returns[candidate]
                                                     if value is not None]))
                                      if paired_sessions else None),
                                     (float(means[index]) if means is not None else None),
                                     (float(lower_bounds[index]) if lower_bounds is not None else None))
                    for index, candidate in enumerate(ordered_ids))
    sessions_met = paired_sessions >= minimum_sessions
    if unresolved_session_ids:
        status = "INCOMPLETE_UNRESOLVED_POSITIONS"
    elif means is None:
        status = "INSUFFICIENT_PAIRED_SESSIONS"
    elif not sessions_met:
        status = "INSUFFICIENT_SESSIONS"
    else:
        threshold = protocol.margin if protocol.criterion == "SUPERIORITY" else -protocol.margin
        criterion_met = (lower_bounds is not None and bool(np.any(lower_bounds > threshold)))
        criterion_label = protocol.criterion.lower()
        status = (f"PREREGISTERED_{criterion_label.upper()}_MARGIN_MET" if criterion_met
                  else "PREREGISTERED_MARGIN_NOT_MET")
    lower_bound_records = (tuple((candidate, float(lower_bounds[index]))
                                 for index, candidate in enumerate(ordered_ids))
                           if lower_bounds is not None else ())
    payload = {"champion_id": champion_id, "challenger_ids": list(ordered_ids),
               "protocol_id": protocol.protocol_id, "protocol_sha256": protocol.sha256,
               "protocol_receipt_sha256": receipt.receipt_sha256,
               "protocol_registered_at_utc": receipt.registered_at_utc.isoformat(),
               "first_eligible_at_utc": protocol.first_eligible_at_utc.astimezone(timezone.utc).isoformat(),
               "replacement_criterion": protocol.criterion, "replacement_margin": protocol.margin,
               "confidence_level": protocol.confidence_level,
               "sessions": [item.isoformat() for item in expected_sessions],
               "paired_sessions": paired_sessions,
               "cash_session_counts": sorted(cash_counts.items()),
               "unresolved_session_ids": unresolved_session_ids,
               "unresolved_by_strategy": sorted(unresolved_counts.items()),
               "position_outcomes": position_outcomes,
               "aligned_capital": True, "capital_per_session": capital_used,
               "cost_schedule_hashes": sorted(cost_hashes),
               "market_snapshot_by_session": [
                   {"session": row.session.isoformat(), "sha256": digest}
                   for row, digest in zip(rows, market_snapshot_hashes, strict=True)
               ],
               "refusal_rules_sha256": next(iter(refusal_hashes)),
               "ledger_source_hashes": ledger_hashes,
               "champion_net_returns": champion_series,
               "challenger_net_returns": challenger_series,
               "candidate_results": [item.__dict__ for item in results],
               "simultaneous_lower_bounds": lower_bound_records,
               "simultaneous_lower_critical_value": lower_critical,
               "observed_best_net_delta": observed_best,
               "familywise_p_value": p_value, "null_critical_value": critical,
               "expected_block_length": expected_block_length, "resamples": resamples,
               "seed": seed, "minimum_sessions": minimum_sessions,
               "minimum_sessions_met": sessions_met, "promotion_allowed": False,
               "status": status}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return ChampionChallengerReport(protocol.protocol_id, protocol.sha256, receipt.receipt_sha256,
                                    receipt.registered_at_utc.isoformat(),
                                    protocol.first_eligible_at_utc.astimezone(timezone.utc).isoformat(),
                                    protocol.criterion, protocol.margin, protocol.confidence_level,
                                    champion_id, ordered_ids, len(rows), paired_sessions,
                                    tuple(sorted(cash_counts.items())), tuple(unresolved_session_ids),
                                    tuple(sorted(unresolved_counts.items())), tuple(position_outcomes),
                                    True, results, lower_bound_records, lower_critical,
                                    observed_best, p_value, critical,
                                    expected_block_length, resamples,
                                    sessions_met, False, status,
                                    tuple((row.session.isoformat(), digest)
                                          for row, digest in zip(rows, market_snapshot_hashes, strict=True)),
                                    next(iter(refusal_hashes)), next(iter(cost_hashes)), digest)
