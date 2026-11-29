"""Point-in-time cross-index, sector-relative, and constituent diagnostics.

The calculator consumes source-stamped observations and never forward-fills an
index or constituent. Weighted concentration is emitted only for a complete,
normalized weight snapshot; equal-weight membership lists are not presented as
index contribution data.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, cast

from financial_brain.forecasting.index_market import BAR, IndexBar15m


class IndexContextError(ValueError):
    """Invalid index observation, constituent snapshot, or as-of contract."""


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise IndexContextError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _sha256(value: str, name: str) -> None:
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise IndexContextError(f"{name} must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class ConstituentReturn:
    symbol: str
    return_fraction: float
    observed_at: datetime
    available_at: datetime
    source_id: str
    source_sha256: str
    weight_fraction: float | None = None
    weight_observed_at: datetime | None = None
    weight_available_at: datetime | None = None
    weight_source_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ConstituentSnapshot:
    index_id: str
    interval_end: datetime
    membership_as_of: date
    membership_available_at: datetime
    membership_source_id: str
    membership_source_sha256: str
    expected_constituents: int
    constituents: tuple[ConstituentReturn, ...]


def _constituent_metrics(snapshot: ConstituentSnapshot | None, *, decision_at: datetime,
                         target_end: datetime, minimum_coverage: float) -> dict[str, Any]:
    empty = {"status": "MISSING", "coverage": 0.0, "count": 0,
             "advancers_fraction": None, "decliners_fraction": None,
             "weighted_advancers_fraction": None, "weight_hhi": None,
             "top_5_weight_fraction": None, "weight_status": "UNAVAILABLE"}
    if snapshot is None:
        return empty
    if (not snapshot.index_id or snapshot.expected_constituents <= 0
            or not snapshot.membership_source_id or not snapshot.constituents):
        raise IndexContextError("constituent snapshot identity, expected count, and rows are required")
    if len(snapshot.constituents) > snapshot.expected_constituents:
        raise IndexContextError("constituent rows exceed the point-in-time membership count")
    membership_available = _utc(snapshot.membership_available_at, "membership_available_at")
    interval_end = _utc(snapshot.interval_end, "constituent interval_end")
    if (membership_available > decision_at or interval_end != target_end
            or snapshot.membership_as_of > interval_end.date()):
        raise IndexContextError("constituent snapshot is future-dated or not aligned to target bar")
    _sha256(snapshot.membership_source_sha256, "membership_source_sha256")
    if len({row.symbol for row in snapshot.constituents}) != len(snapshot.constituents):
        raise IndexContextError("constituent symbols must be unique")

    eligible: list[ConstituentReturn] = []
    for row in snapshot.constituents:
        if not row.symbol or not row.source_id or not math.isfinite(row.return_fraction):
            raise IndexContextError("constituent return identity and finite return are required")
        _sha256(row.source_sha256, "constituent source_sha256")
        observed = _utc(row.observed_at, "constituent observed_at")
        available = _utc(row.available_at, "constituent available_at")
        if observed != target_end or observed > decision_at or available < observed or available > decision_at:
            raise IndexContextError("constituent return is unavailable or misaligned at decision time")
        eligible.append(row)

    coverage = min(len(eligible) / snapshot.expected_constituents, 1.0)
    adequate = coverage >= minimum_coverage
    count = len(eligible)
    up = sum(row.return_fraction > 0 for row in eligible) / count if count else None
    down = sum(row.return_fraction < 0 for row in eligible) / count if count else None

    weight_rows = []
    for row in eligible:
        if row.weight_fraction is None:
            continue
        if (not math.isfinite(row.weight_fraction) or row.weight_fraction < 0
                or row.weight_observed_at is None or row.weight_available_at is None
                or row.weight_source_sha256 is None):
            raise IndexContextError("constituent weights need finite values and source timestamps/hash")
        weight_observed = _utc(row.weight_observed_at, "weight_observed_at")
        weight_available = _utc(row.weight_available_at, "weight_available_at")
        _sha256(row.weight_source_sha256, "weight_source_sha256")
        if (weight_observed > decision_at or weight_available < weight_observed
                or weight_available > decision_at):
            raise IndexContextError("constituent weight is unavailable at decision time")
        weight_rows.append(row)

    total_weight = sum(row.weight_fraction or 0.0 for row in weight_rows)
    complete_weights = (len(eligible) == snapshot.expected_constituents
                        and len(weight_rows) == snapshot.expected_constituents
                        and abs(total_weight - 1.0) <= 0.02 and total_weight > 0)
    hhi = top5 = weighted_up = None
    weight_status = "COMPLETE" if complete_weights else ("PARTIAL" if weight_rows else "UNAVAILABLE")
    if complete_weights:
        normalized_weights = []
        weighted_up_value = 0.0
        for row in weight_rows:
            normalized = cast(float, row.weight_fraction) / total_weight
            normalized_weights.append(normalized)
            if row.return_fraction > 0:
                weighted_up_value += normalized
        weights = sorted(normalized_weights, reverse=True)
        hhi = sum(weight * weight for weight in weights)
        top5 = sum(weights[:5])
        weighted_up = weighted_up_value

    return {"status": "AVAILABLE" if adequate else "LOW_COVERAGE",
            "coverage": coverage, "count": count,
            "advancers_fraction": up if adequate else None,
            "decliners_fraction": down if adequate else None,
            "weighted_advancers_fraction": weighted_up,
            "weight_hhi": hhi, "top_5_weight_fraction": top5,
            "weight_status": weight_status,
            "membership_source_id": snapshot.membership_source_id,
            "membership_source_sha256": snapshot.membership_source_sha256}


def _known_bars(bars: Sequence[IndexBar15m], decision_at: datetime) -> dict[datetime, float]:
    known: dict[datetime, float] = {}
    for bar in bars:
        end = _utc(bar.end, "bar end")
        available = _utc(bar.available_at, "bar available_at")
        if end > decision_at or available > decision_at:
            continue
        if (not math.isfinite(bar.close) or bar.close <= 0 or bar.start >= bar.end
                or bar.end - bar.start != BAR):
            raise IndexContextError("index bars need positive closes and 15-minute intervals")
        if end in known:
            raise IndexContextError("duplicate index bar end time")
        known[end] = bar.close
    return known


def _aligned_return_pairs(left: Mapping[datetime, float], right: Mapping[datetime, float]
                          ) -> list[tuple[float, float]]:
    times = sorted(set(left).intersection(right))
    pairs = []
    for previous, current in zip(times, times[1:]):
        if previous.date() != current.date() or current - previous != BAR:
            continue
        pairs.append((left[current] / left[previous] - 1.0,
                      right[current] / right[previous] - 1.0))
    return pairs


def _correlation(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    xs, ys = [pair[0] for pair in pairs], [pair[1] for pair in pairs]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    if var_x <= 0 or var_y <= 0:
        return None
    return max(-1.0, min(1.0, cov / math.sqrt(var_x * var_y)))


def build_index_context(index_bars: Mapping[str, Sequence[IndexBar15m]], *,
                        target_index: str, bank_index: str, sector_indices: Sequence[str],
                        decision_at: datetime, lookback: int = 20,
                        constituents: ConstituentSnapshot | None = None,
                        minimum_constituent_coverage: float = 0.8,
                        max_bar_age_seconds: float = 1020.0) -> dict[str, Any]:
    """Build same-clock index co-movement, relative strength, and constituent breadth.

    All bars and constituents must be known at ``decision_at``. Cross-index prices
    are intersected on exact 15-minute end times, with no forward fill. Constituents
    report simple breadth at the target bar; concentration requires all expected,
    source-stamped weights to sum to 1 within two percentage points.
    """
    cutoff = _utc(decision_at, "decision_at")
    if (not target_index or not bank_index or target_index == bank_index or lookback < 3
            or not 0 < minimum_constituent_coverage <= 1 or not math.isfinite(max_bar_age_seconds)
            or max_bar_age_seconds < 0):
        raise IndexContextError("distinct target/bank indices, lookback >= 3 and valid coverage are required")
    if target_index not in index_bars or bank_index not in index_bars:
        raise IndexContextError("target and bank index bars are required")
    series = {name: _known_bars(bars, cutoff) for name, bars in index_bars.items()}
    target, bank = series[target_index], series[bank_index]
    common_times = sorted(set(target).intersection(bank))
    if len(common_times) < 2:
        raise IndexContextError("target and bank index need at least two aligned bars")
    aligned_end = common_times[-1]
    if aligned_end != max(target) or aligned_end != max(bank):
        raise IndexContextError("target and bank index latest bars are not on the same interval")
    if (cutoff - aligned_end).total_seconds() > max_bar_age_seconds:
        raise IndexContextError("latest aligned index bar is stale at decision time")
    prev_end = next((end for end in reversed(common_times[:-1])
                     if end.date() == aligned_end.date() and aligned_end - end == BAR), None)
    target_return = target[aligned_end] / target[prev_end] - 1 if prev_end else None
    bank_return = bank[aligned_end] / bank[prev_end] - 1 if prev_end else None
    pair_series = _aligned_return_pairs(target, bank)[-lookback:]

    relative: dict[str, float | None] = {}
    sector_returns: dict[str, float | None] = {}
    for name in sector_indices:
        if not name or name in {target_index, bank_index}:
            raise IndexContextError("sector series must be distinct from target and bank indices")
        sector = series.get(name, {})
        aligned = sorted(set(target).intersection(sector))
        sector_prev = next((end for end in reversed(aligned[:-1])
                            if end.date() == aligned_end.date() and aligned_end - end == BAR), None)
        if aligned_end not in sector or sector_prev is None or prev_end is None:
            sector_returns[name] = None
            relative[name] = None
            continue
        ret = sector[aligned_end] / sector[sector_prev] - 1
        sector_returns[name] = ret
        relative[name] = ret - target_return if target_return is not None else None

    if constituents is not None and constituents.index_id != target_index:
        raise IndexContextError("constituent snapshot index differs from target index")
    breadth = _constituent_metrics(constituents, decision_at=cutoff, target_end=aligned_end,
                                   minimum_coverage=minimum_constituent_coverage)
    corr = _correlation(pair_series)
    return {
        "schema": "fb.cross-index-context.v1", "decision_at": cutoff.isoformat(),
        "aligned_bar_end": aligned_end.isoformat(), "target_index": target_index,
        "bank_index": bank_index, "target_return_15m": target_return,
        "bank_return_15m": bank_return, "bank_relative_return_15m": (
            bank_return - target_return if bank_return is not None and target_return is not None else None),
        "target_bank_correlation_15m": corr, "correlation_observations": len(pair_series),
        "sector_returns_15m": sector_returns, "sector_relative_returns_15m": relative,
        "constituent_breadth": breadth,
    }
