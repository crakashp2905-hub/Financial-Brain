"""Past-only cross-sectional signal neutralization against Indian equity exposures."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np


NUMERIC_CONTROLS = ("size", "liquidity", "beta", "corporate_action")


class NeutralizationError(ValueError):
    """Invalid point-in-time exposure panel or incompatible fitted model."""


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise NeutralizationError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class NeutralizationObservation:
    asset_id: str
    observed_at: datetime
    available_at: datetime
    signal: float
    sector: str
    size: float
    liquidity: float
    beta: float
    corporate_action: float

    def __post_init__(self) -> None:
        if not self.asset_id.strip() or not self.sector.strip():
            raise NeutralizationError("asset and sector identities are required")
        observed = _utc(self.observed_at, "observed_at")
        available = _utc(self.available_at, "available_at")
        if available > observed:
            raise NeutralizationError("exposures must be available by their observation/decision timestamp")
        if not all(math.isfinite(value) for value in
                   (self.signal, self.size, self.liquidity, self.beta, self.corporate_action)):
            raise NeutralizationError("signal and exposure values must be finite")


def _fingerprint(rows: list[NeutralizationObservation]) -> str:
    payload = [{
        "asset_id": row.asset_id, "observed_at": _utc(row.observed_at, "observed_at").isoformat(),
        "available_at": _utc(row.available_at, "available_at").isoformat(),
        "signal": row.signal, "sector": row.sector, "size": row.size,
        "liquidity": row.liquidity, "beta": row.beta, "corporate_action": row.corporate_action,
    } for row in sorted(rows, key=lambda item: (item.observed_at, item.asset_id))]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PastOnlyNeutralizer:
    decision_at: datetime
    training_end: datetime
    sector_levels: tuple[str, ...]
    active_controls: tuple[str, ...]
    unsupported_controls: tuple[str, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]
    coefficients: tuple[float, ...]
    feature_count: int
    training_rows: int
    training_sessions: int
    training_panel_sha256: str

    def transform(self, observations: list[NeutralizationObservation]) -> dict[str, Any]:
        """Apply frozen prior-sample coefficients to one current cross-section."""
        if not observations:
            raise NeutralizationError("current cross-section cannot be empty")
        assets = [row.asset_id for row in observations]
        if len(set(assets)) != len(assets):
            raise NeutralizationError("current cross-section asset IDs must be unique")
        decision = _utc(self.decision_at, "decision_at")
        if any(_utc(row.observed_at, "observed_at") != decision for row in observations):
            raise NeutralizationError("current cross-section rows must share the fitted decision timestamp")
        unknown = sorted({row.sector for row in observations} - set(self.sector_levels))
        if unknown:
            raise NeutralizationError(f"current sectors absent from past training universe: {unknown}")
        matrix = _design(observations, self.sector_levels, self.active_controls,
                         self.means, self.scales)
        if matrix.shape[1] != self.feature_count:
            raise NeutralizationError("fitted neutralizer design does not match the current cross-section")
        raw = np.asarray([row.signal for row in observations], dtype=float)
        residual = raw - matrix @ np.asarray(self.coefficients, dtype=float)
        transformed = [{"asset_id": row.asset_id, "signal": row.signal,
                       "neutralized_signal": float(value)}
                      for row, value in zip(observations, residual, strict=True)]
        return {
            "schema": "fb.past-only-neutralization.v1", "decision_at": decision.isoformat(),
            "training_end": _utc(self.training_end, "training_end").isoformat(),
            "training_rows": self.training_rows, "training_sessions": self.training_sessions,
            "training_panel_sha256": self.training_panel_sha256,
            "active_controls": list(self.active_controls),
            "unsupported_controls": list(self.unsupported_controls),
            "status": "COMPLETE" if not self.unsupported_controls else "DEGRADED",
            "observations": transformed,
            "current_panel_sha256": _fingerprint(observations),
        }


def _design(rows: list[NeutralizationObservation] | tuple[NeutralizationObservation, ...],
            sectors: tuple[str, ...], controls: tuple[str, ...],
            means: tuple[float, ...], scales: tuple[float, ...]) -> np.ndarray:
    columns = [np.ones(len(rows), dtype=float)]
    for sector in sectors[1:]:
        columns.append(np.asarray([float(row.sector == sector) for row in rows]))
    for index, control in enumerate(controls):
        values = np.asarray([float(getattr(row, control)) for row in rows], dtype=float)
        columns.append((values - means[index]) / scales[index])
    return np.column_stack(columns)


def fit_past_only_neutralizer(training: list[NeutralizationObservation], *,
                              decision_at: datetime, minimum_rows: int = 20,
                              minimum_sessions: int = 3) -> PastOnlyNeutralizer:
    """Fit signal-on-exposure coefficients using only feature observations before decision time.

    Constant controls are omitted and surfaced as unsupported. The current cross-section
    is never used to fit or refit the coefficients.
    """
    decision = _utc(decision_at, "decision_at")
    if minimum_rows < 5 or minimum_sessions < 2 or len(training) < minimum_rows:
        raise NeutralizationError("past training panel is below its configured minimum")
    if any(not isinstance(row, NeutralizationObservation) for row in training):
        raise NeutralizationError("training rows must be typed neutralization observations")
    if len({(row.observed_at, row.asset_id) for row in training}) != len(training):
        raise NeutralizationError("training observations must be unique per timestamp and asset")
    if any(_utc(row.observed_at, "training observed_at") >= decision for row in training):
        raise NeutralizationError("training samples must be strictly earlier than decision time")
    sessions = sorted({_utc(row.observed_at, "training observed_at") for row in training})
    if len(sessions) < minimum_sessions:
        raise NeutralizationError("past training panel has too few distinct sessions")
    sector_levels = tuple(sorted({row.sector for row in training}))
    means, scales, active, unsupported = [], [], [], []
    for control in NUMERIC_CONTROLS:
        values = np.asarray([getattr(row, control) for row in training], dtype=float)
        mean, scale = float(values.mean()), float(values.std())
        if scale <= 1e-12:
            unsupported.append(control)
        else:
            active.append(control)
            means.append(mean)
            scales.append(scale)
    if len(sector_levels) < 2:
        unsupported.append("sector")
        used_sectors: tuple[str, ...] = sector_levels
    else:
        used_sectors = sector_levels
    matrix = _design(training, used_sectors, tuple(active), tuple(means), tuple(scales))
    values = np.asarray([row.signal for row in training], dtype=float)
    coefficients, _, rank, _ = np.linalg.lstsq(matrix, values, rcond=None)
    if rank < matrix.shape[1]:
        raise NeutralizationError("past neutralization design is rank deficient")
    return PastOnlyNeutralizer(
        decision_at=decision, training_end=max(sessions), sector_levels=used_sectors,
        active_controls=tuple(active), unsupported_controls=tuple(unsupported),
        means=tuple(means), scales=tuple(scales), coefficients=tuple(float(v) for v in coefficients),
        feature_count=matrix.shape[1], training_rows=len(training), training_sessions=len(sessions),
        training_panel_sha256=_fingerprint(training),
    )
