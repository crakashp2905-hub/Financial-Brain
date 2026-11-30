"""Matched, cost-aware null and ablation controls for strategy candidates."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class StrategyControlError(ValueError):
    """Control comparison is incomplete, unmatched, or invalid."""


class ControlKind(StrEnum):
    RANDOM_BOOK = "RANDOM_BOOK"
    TIME_SHIFTED_SIGNAL = "TIME_SHIFTED_SIGNAL"
    SECTOR_NEUTRAL = "SECTOR_NEUTRAL"
    EQUAL_TURNOVER = "EQUAL_TURNOVER"


class ControlResult(StrEnum):
    EXCEEDS = "EXCEEDS"
    DOES_NOT_EXCEED = "DOES_NOT_EXCEED"
    INCONCLUSIVE = "INCONCLUSIVE"


def _sha(value: str, name: str) -> None:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise StrategyControlError(f"{name} must be lowercase SHA-256")


def _finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise StrategyControlError(f"{name} must be finite")


@dataclass(frozen=True, slots=True)
class NetReturnBar:
    at: datetime
    gross_return: float
    costs: float
    net_return: float

    def __post_init__(self) -> None:
        if not isinstance(self.at, datetime) or self.at.tzinfo is None or self.at.utcoffset() is None:
            raise StrategyControlError("return observation time must be timezone-aware")
        for value, name in ((self.gross_return, "gross return"), (self.costs, "costs"),
                            (self.net_return, "net return")):
            _finite(value, name)
        if self.costs < 0:
            raise StrategyControlError("trading costs cannot be negative")
        if not math.isclose(self.net_return, self.gross_return - self.costs,
                            rel_tol=1e-10, abs_tol=1e-12):
            raise StrategyControlError("net return must equal gross return minus costs")


@dataclass(frozen=True, slots=True)
class StrategyControl:
    control_id: str
    kind: ControlKind
    observations: tuple[NetReturnBar, ...]
    source_manifest_sha256: str
    generation_protocol_sha256: str
    random_book_statistics: tuple[float, ...] = ()
    candidate_statistic: float | None = None
    candidate_name_count: int | None = None
    control_name_count: int | None = None
    candidate_turnover: float | None = None
    control_turnover: float | None = None
    candidate_universe_sha256: str | None = None
    control_universe_sha256: str | None = None
    time_shift_bars: int | None = None
    sector_map_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.control_id, str) or not self.control_id.strip():
            raise StrategyControlError("control ID is required")
        if not isinstance(self.kind, ControlKind):
            raise StrategyControlError("control kind must be typed")
        _sha(self.source_manifest_sha256, "control source manifest hash")
        _sha(self.generation_protocol_sha256, "control generation protocol hash")
        if (not isinstance(self.observations, tuple) or len(self.observations) < 2
                or any(not isinstance(row, NetReturnBar) for row in self.observations)):
            raise StrategyControlError("control needs at least two typed return observations")
        if any(left.at >= right.at for left, right in zip(self.observations, self.observations[1:])):
            raise StrategyControlError("control return timestamps must strictly increase")
        if self.kind is ControlKind.RANDOM_BOOK:
            if (len(self.random_book_statistics) < 200 or self.candidate_statistic is None
                    or self.candidate_name_count is None or self.control_name_count is None):
                raise StrategyControlError("random-book control requires 200 draws, candidate statistic, and matched sizes")
            _finite(self.candidate_statistic, "candidate null statistic")
            for value in self.random_book_statistics:
                _finite(value, "random-book null statistic")
            if type(self.candidate_name_count) is not int or type(self.control_name_count) is not int:
                raise StrategyControlError("matched book sizes must be integer counts")
            if self.candidate_name_count <= 0 or self.control_name_count != self.candidate_name_count:
                raise StrategyControlError("random books must match candidate name count")
            if self.candidate_turnover is None or self.control_turnover is None:
                raise StrategyControlError("random books must match measured candidate turnover")
            _finite(self.candidate_turnover, "candidate random-book turnover")
            _finite(self.control_turnover, "control random-book turnover")
            if (self.candidate_turnover < 0 or self.control_turnover < 0
                    or not math.isclose(self.candidate_turnover, self.control_turnover,
                                        rel_tol=1e-6, abs_tol=1e-9)):
                raise StrategyControlError("random-book control does not match candidate turnover")
            if self.candidate_universe_sha256 is None or self.control_universe_sha256 is None:
                raise StrategyControlError("random books must identify the eligible universe")
            _sha(self.candidate_universe_sha256, "candidate universe hash")
            _sha(self.control_universe_sha256, "control universe hash")
            if self.candidate_universe_sha256 != self.control_universe_sha256:
                raise StrategyControlError("random-book control does not use the candidate universe")
        if self.kind is ControlKind.EQUAL_TURNOVER:
            if self.candidate_turnover is None or self.control_turnover is None:
                raise StrategyControlError("equal-turnover control requires measured candidate/control turnover")
            _finite(self.candidate_turnover, "candidate turnover")
            _finite(self.control_turnover, "control turnover")
            if self.candidate_turnover < 0 or self.control_turnover < 0:
                raise StrategyControlError("turnover cannot be negative")
            if not math.isclose(self.candidate_turnover, self.control_turnover,
                                rel_tol=1e-6, abs_tol=1e-9):
                raise StrategyControlError("equal-turnover control does not match candidate turnover")
        if self.kind is ControlKind.TIME_SHIFTED_SIGNAL:
            if type(self.time_shift_bars) is not int or self.time_shift_bars <= 0:
                raise StrategyControlError("time-shifted signal must use a positive frozen shift")
        if self.kind is ControlKind.SECTOR_NEUTRAL:
            if self.sector_map_sha256 is None:
                raise StrategyControlError("sector-neutral control requires the point-in-time sector map hash")
            _sha(self.sector_map_sha256, "sector map hash")


@dataclass(frozen=True, slots=True)
class ControlOutcome:
    kind: ControlKind
    result: ControlResult
    observations: int
    mean_net_excess: float
    standard_error: float
    confidence_interval_95: tuple[float, float]
    random_book_q95: float | None
    provenance_sha256: str


@dataclass(frozen=True, slots=True)
class StrategyControlReport:
    outcomes: tuple[ControlOutcome, ...]
    matched_period_sha256: str
    evidence_sha256: str
    report_sha256: str

    @property
    def passes_all_controls(self) -> bool:
        return len(self.outcomes) == len(ControlKind) and all(
            row.result is ControlResult.EXCEEDS for row in self.outcomes
        )

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_matched_controls.v1",
            "matched_period_sha256": self.matched_period_sha256,
            "evidence_sha256": self.evidence_sha256,
            "outcomes": [{
                "kind": row.kind.value, "result": row.result.value,
                "observations": row.observations, "mean_net_excess": row.mean_net_excess,
                "standard_error": row.standard_error,
                "confidence_interval_95": list(row.confidence_interval_95),
                "random_book_q95": row.random_book_q95,
                "provenance_sha256": row.provenance_sha256,
            } for row in self.outcomes],
        }

    def verify_hash(self) -> bool:
        encoded = json.dumps(self.body(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode()).hexdigest() == self.report_sha256


def _nw_se(values: tuple[float, ...]) -> float:
    n = len(values)
    mean = math.fsum(values) / n
    centered = tuple(value - mean for value in values)
    lags = min(5, n // 4)
    variance = math.fsum(value * value for value in centered) / n
    for lag in range(1, lags + 1):
        covariance = math.fsum(centered[i] * centered[i - lag] for i in range(lag, n)) / n
        variance += 2 * (1 - lag / (lags + 1)) * covariance
    return math.sqrt(max(0.0, variance) / n)


def compare_strategy_controls(
    candidate: tuple[NetReturnBar, ...],
    controls: tuple[StrategyControl, ...],
    *,
    candidate_manifest_sha256: str,
    evaluation_protocol_sha256: str,
    minimum_observations: int = 30,
) -> StrategyControlReport:
    """Compare candidate net return against all four required matched controls."""
    if (not isinstance(candidate, tuple) or len(candidate) < 2
            or any(not isinstance(row, NetReturnBar) for row in candidate)):
        raise StrategyControlError("candidate needs a typed chronological net-return series")
    if any(left.at >= right.at for left, right in zip(candidate, candidate[1:])):
        raise StrategyControlError("candidate return timestamps must strictly increase")
    if not isinstance(controls, tuple) or any(not isinstance(row, StrategyControl) for row in controls):
        raise StrategyControlError("controls must be an immutable tuple of typed runs")
    if {row.kind for row in controls} != set(ControlKind) or len(controls) != len(ControlKind):
        raise StrategyControlError("comparison requires exactly one run for each of four control types")
    if type(minimum_observations) is not int or minimum_observations < 3:
        raise StrategyControlError("minimum observations must be an integer of at least three")
    _sha(candidate_manifest_sha256, "candidate source manifest hash")
    _sha(evaluation_protocol_sha256, "evaluation protocol hash")
    timestamps = tuple(row.at for row in candidate)
    results: list[ControlOutcome] = []
    evidence_controls: list[dict[str, object]] = []
    for control in sorted(controls, key=lambda row: row.kind.value):
        if tuple(row.at for row in control.observations) != timestamps:
            raise StrategyControlError(f"{control.kind.value} control does not use the matched candidate periods")
        excess = tuple(real.net_return - null.net_return
                       for real, null in zip(candidate, control.observations, strict=True))
        mean = math.fsum(excess) / len(excess)
        se = _nw_se(excess)
        lower, upper = mean - 1.96 * se, mean + 1.96 * se
        random_q95 = None
        if control.kind is ControlKind.RANDOM_BOOK:
            ordered = sorted(control.random_book_statistics)
            random_q95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
            exceeds_null = control.candidate_statistic is not None and control.candidate_statistic > random_q95
        else:
            exceeds_null = True
        if len(excess) < minimum_observations:
            result = ControlResult.INCONCLUSIVE
        elif lower > 0 and exceeds_null:
            result = ControlResult.EXCEEDS
        elif upper <= 0 or not exceeds_null:
            result = ControlResult.DOES_NOT_EXCEED
        else:
            result = ControlResult.INCONCLUSIVE
        provenance: dict[str, object] = {
            "control_id": control.control_id, "kind": control.kind.value,
            "source_manifest_sha256": control.source_manifest_sha256,
            "generation_protocol_sha256": control.generation_protocol_sha256,
            "random_book_statistics": list(control.random_book_statistics),
            "candidate_statistic": control.candidate_statistic,
            "candidate_name_count": control.candidate_name_count,
            "control_name_count": control.control_name_count,
            "candidate_turnover": control.candidate_turnover,
            "control_turnover": control.control_turnover,
            "candidate_universe_sha256": control.candidate_universe_sha256,
            "control_universe_sha256": control.control_universe_sha256,
            "time_shift_bars": control.time_shift_bars,
            "sector_map_sha256": control.sector_map_sha256,
            "observations": [{"at": row.at.isoformat(), "gross": row.gross_return,
                              "costs": row.costs, "net": row.net_return}
                             for row in control.observations],
        }
        provenance_hash = hashlib.sha256(json.dumps(provenance, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()
        evidence_controls.append(provenance)
        results.append(ControlOutcome(control.kind, result, len(excess), mean, se,
                                      (lower, upper), random_q95, provenance_hash))
    period_body = [row.at.isoformat() for row in candidate]
    period_hash = hashlib.sha256(json.dumps(period_body, separators=(",", ":")).encode()).hexdigest()
    evidence_body = {
        "candidate_manifest_sha256": candidate_manifest_sha256,
        "evaluation_protocol_sha256": evaluation_protocol_sha256,
        "candidate_observations": [{"at": row.at.isoformat(), "gross": row.gross_return,
                                    "costs": row.costs, "net": row.net_return}
                                   for row in candidate],
        "controls": evidence_controls,
    }
    evidence_hash = hashlib.sha256(json.dumps(evidence_body, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    report = StrategyControlReport(tuple(results), period_hash, evidence_hash, "")
    report_hash = hashlib.sha256(json.dumps(report.body(), sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return StrategyControlReport(tuple(results), period_hash, evidence_hash, report_hash)


__all__ = ["ControlKind", "ControlOutcome", "ControlResult", "NetReturnBar",
           "StrategyControl", "StrategyControlError", "StrategyControlReport",
           "compare_strategy_controls"]
