"""Configurable, restart-isolated boundaries for sequential learning episodes."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class EpisodeBoundaryError(ValueError):
    """Episode boundary configuration or coordinates are incomplete."""


class EpisodeBoundary(StrEnum):
    INSTRUMENT = "INSTRUMENT"
    SESSION = "SESSION"
    MONTH = "MONTH"
    OPTION_EXPIRY = "OPTION_EXPIRY"
    ACCOUNT_RESTART = "ACCOUNT_RESTART"


@dataclass(frozen=True, slots=True)
class EpisodeCoordinates:
    account_id: str
    account_epoch: str
    instrument_id: str
    session_id: str
    session_date: date
    option_expiry: date | None = None

    def __post_init__(self) -> None:
        for name in ("account_id", "account_epoch", "instrument_id", "session_id"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise EpisodeBoundaryError(f"{name} is required")
        if not isinstance(self.session_date, date):
            raise EpisodeBoundaryError("session_date must be a date")
        if self.option_expiry is not None and not isinstance(self.option_expiry, date):
            raise EpisodeBoundaryError("option_expiry must be a date when supplied")


@dataclass(frozen=True, slots=True)
class EpisodeBoundaryPolicy:
    policy_id: str
    boundaries: frozenset[EpisodeBoundary] = frozenset(EpisodeBoundary)

    def __post_init__(self) -> None:
        if not self.policy_id.strip():
            raise EpisodeBoundaryError("policy_id is required")
        if (not isinstance(self.boundaries, frozenset) or not self.boundaries
                or any(not isinstance(item, EpisodeBoundary) for item in self.boundaries)):
            raise EpisodeBoundaryError("boundaries must be a nonempty set of typed dimensions")
        required = {EpisodeBoundary.INSTRUMENT, EpisodeBoundary.ACCOUNT_RESTART}
        if not required.issubset(self.boundaries):
            raise EpisodeBoundaryError("instrument and account-restart boundaries are mandatory")

    def identity(self, coordinates: EpisodeCoordinates) -> dict[str, str]:
        if not isinstance(coordinates, EpisodeCoordinates):
            raise EpisodeBoundaryError("typed episode coordinates are required")
        body: dict[str, str] = {
            "policy_id": self.policy_id,
            "account_id": coordinates.account_id,
            "account_epoch": coordinates.account_epoch,
            "instrument_id": coordinates.instrument_id,
        }
        if EpisodeBoundary.SESSION in self.boundaries:
            body["session_id"] = coordinates.session_id
            body["session_date"] = coordinates.session_date.isoformat()
        if EpisodeBoundary.MONTH in self.boundaries:
            body["calendar_month"] = coordinates.session_date.strftime("%Y-%m")
        if EpisodeBoundary.OPTION_EXPIRY in self.boundaries:
            body["option_expiry"] = coordinates.option_expiry.isoformat() if coordinates.option_expiry else "CASH"
        return body

    def episode_id(self, coordinates: EpisodeCoordinates) -> str:
        body = self.identity(coordinates)
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def boundary_reasons(self, previous: EpisodeCoordinates,
                         current: EpisodeCoordinates) -> tuple[EpisodeBoundary, ...]:
        reasons: set[EpisodeBoundary] = set()
        if previous.account_id != current.account_id or previous.account_epoch != current.account_epoch:
            reasons.add(EpisodeBoundary.ACCOUNT_RESTART)
        if previous.instrument_id != current.instrument_id:
            reasons.add(EpisodeBoundary.INSTRUMENT)
        if (EpisodeBoundary.SESSION in self.boundaries
                and (previous.session_id != current.session_id or previous.session_date != current.session_date)):
            reasons.add(EpisodeBoundary.SESSION)
        if (EpisodeBoundary.MONTH in self.boundaries
                and (previous.session_date.year, previous.session_date.month)
                != (current.session_date.year, current.session_date.month)):
            reasons.add(EpisodeBoundary.MONTH)
        if (EpisodeBoundary.OPTION_EXPIRY in self.boundaries
                and previous.option_expiry != current.option_expiry):
            reasons.add(EpisodeBoundary.OPTION_EXPIRY)
        return tuple(sorted(reasons, key=lambda item: item.value))

    def continues(self, previous: EpisodeCoordinates, current: EpisodeCoordinates) -> bool:
        return not self.boundary_reasons(previous, current)


__all__ = ["EpisodeBoundary", "EpisodeBoundaryError", "EpisodeBoundaryPolicy", "EpisodeCoordinates"]
