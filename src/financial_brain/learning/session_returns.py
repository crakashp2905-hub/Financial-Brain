"""Complete session-level portfolio return series, including explicit cash days."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum
from typing import Any


class SessionReturnError(ValueError):
    """Session coverage or return evidence is incomplete or invalid."""


class SessionActivity(StrEnum):
    TRADED = "TRADED"
    CASH_NO_TRADE = "CASH_NO_TRADE"
    UNAVAILABLE = "UNAVAILABLE"


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise SessionReturnError(f"{field} must be decimal") from exc
    if not number.is_finite():
        raise SessionReturnError(f"{field} must be finite")
    return number


@dataclass(frozen=True, slots=True)
class SessionReturnObservation:
    session_id: str
    activity: SessionActivity
    net_return: Decimal | None
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise SessionReturnError("session ID is required")
        if not isinstance(self.activity, SessionActivity):
            raise SessionReturnError("session activity must be typed")
        if self.net_return is not None:
            value = _decimal(self.net_return, "session net return")
            if value <= -1:
                raise SessionReturnError("session return cannot be less than or equal to -100%")
            object.__setattr__(self, "net_return", value)
        if (not isinstance(self.evidence_sha256, str) or len(self.evidence_sha256) != 64
                or any(char not in "0123456789abcdef" for char in self.evidence_sha256)):
            raise SessionReturnError("session evidence SHA-256 is required")
        if self.activity is SessionActivity.TRADED and self.net_return is None:
            raise SessionReturnError("traded session requires a reconciled net return")
        if self.activity is SessionActivity.CASH_NO_TRADE and self.net_return != 0:
            raise SessionReturnError("cash/no-trade session must have explicit zero net return")
        if self.activity is SessionActivity.UNAVAILABLE:
            raise SessionReturnError("unavailable session cannot be scored as a zero-return session")


@dataclass(frozen=True, slots=True)
class SessionReturnSeries:
    session_ids: tuple[str, ...]
    session_returns: tuple[Decimal, ...]
    compounded_net_return: Decimal
    annualized_sharpe: Decimal | None
    risk_free_per_session: Decimal
    sessions_per_year: int
    record_sha256: str


def build_session_return_series(*, expected_sessions: tuple[str, ...],
                                observations: tuple[SessionReturnObservation, ...],
                                sessions_per_year: int = 252,
                                risk_free_per_session: Decimal | str | int = 0) -> SessionReturnSeries:
    """Require exact scheduled-session coverage and preserve explicit cash days."""
    if not expected_sessions or any(not isinstance(s, str) or not s.strip() for s in expected_sessions):
        raise SessionReturnError("expected session schedule is required")
    if len(set(expected_sessions)) != len(expected_sessions):
        raise SessionReturnError("expected session IDs must be unique")
    if type(sessions_per_year) is not int or sessions_per_year <= 0:
        raise SessionReturnError("sessions per year must be a positive integer")
    if not isinstance(observations, tuple):
        raise SessionReturnError("session observations must be an ordered tuple")
    observed_ids = tuple(row.session_id for row in observations)
    if observed_ids != expected_sessions:
        raise SessionReturnError("observations must exactly match every expected session in order")
    returns = tuple(row.net_return for row in observations)
    if any(value is None for value in returns):
        raise SessionReturnError("all scheduled sessions require a scoreable return")
    values = tuple(value for value in returns if value is not None)
    risk_free = _decimal(risk_free_per_session, "risk-free return")
    with localcontext() as context:
        context.prec = 34
        wealth = Decimal(1)
        for value in values:
            wealth *= Decimal(1) + value
        compounded = wealth - Decimal(1)
        excess = tuple(value - risk_free for value in values)
        sharpe: Decimal | None = None
        if len(excess) >= 2:
            mean = sum(excess, Decimal(0)) / Decimal(len(excess))
            variance = sum(((value - mean) ** 2 for value in excess), Decimal(0)) / Decimal(len(excess) - 1)
            if variance > 0:
                sharpe = (mean / variance.sqrt()) * Decimal(sessions_per_year).sqrt()
    body: dict[str, Any] = {
        "schema": "fb.learning.complete_session_return_series.v1",
        "session_ids": list(expected_sessions),
        "session_returns": [str(value) for value in values],
        "activity": [row.activity.value for row in observations],
        "evidence_sha256": [row.evidence_sha256 for row in observations],
        "compounded_net_return": str(compounded),
        "annualized_sharpe": None if sharpe is None else str(sharpe),
        "risk_free_per_session": str(risk_free),
        "sessions_per_year": sessions_per_year,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode()).hexdigest()
    return SessionReturnSeries(expected_sessions, values, compounded, sharpe, risk_free,
                               sessions_per_year, digest)
