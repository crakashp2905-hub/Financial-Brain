"""Compare net strategy returns by frozen market regime and calendar block."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone


class RegimePerformanceError(ValueError):
    """Invalid frozen calendar, regime assignment, or session return evidence."""


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _compound(values: list[float]) -> float:
    return math.prod(1.0 + value for value in values) - 1.0


def _positive_share(values: list[float]) -> float:
    positive_total = sum(value for value in values if value > 0)
    return max((max(value, 0.0) / positive_total for value in values), default=0.0) \
        if positive_total > 0 else 1.0


@dataclass(frozen=True, slots=True)
class FrozenRegimeCalendarPolicy:
    policy_id: str
    frozen_at_utc: datetime
    first_session: date
    last_session_exclusive: date
    expected_session_dates: tuple[date, ...]
    expected_regimes: tuple[str, ...]
    regime_classifier_sha256: str
    market_calendar_sha256: str
    minimum_sessions_per_regime: int = 20
    block_months: int = 3
    minimum_calendar_blocks: int = 4
    maximum_single_session_positive_share: float = 0.50
    maximum_calendar_block_positive_share: float = 0.60

    def __post_init__(self) -> None:
        if not self.policy_id.strip():
            raise RegimePerformanceError("policy_id is required")
        if self.frozen_at_utc.tzinfo is None or self.frozen_at_utc.utcoffset() is None:
            raise RegimePerformanceError("policy freeze timestamp must be timezone-aware")
        if self.frozen_at_utc.astimezone(timezone.utc).date() >= self.first_session:
            raise RegimePerformanceError("policy must be frozen before the first eligible session")
        if (self.first_session.day != 1 or self.last_session_exclusive.day != 1
                or self.first_session >= self.last_session_exclusive):
            raise RegimePerformanceError("evaluation window must use aligned month boundaries")
        span = ((self.last_session_exclusive.year - self.first_session.year) * 12
                + self.last_session_exclusive.month - self.first_session.month)
        if type(self.block_months) is not int or self.block_months < 1 or span % self.block_months:
            raise RegimePerformanceError("calendar block size must evenly partition the frozen window")
        if (tuple(sorted(set(self.expected_session_dates))) != self.expected_session_dates
                or not self.expected_session_dates
                or self.expected_session_dates[0] < self.first_session
                or self.expected_session_dates[-1] >= self.last_session_exclusive):
            raise RegimePerformanceError("expected session dates must be sorted, unique, and inside the window")
        if (tuple(sorted(set(self.expected_regimes))) != self.expected_regimes
                or len(self.expected_regimes) < 2
                or any(not item.strip() for item in self.expected_regimes)):
            raise RegimePerformanceError("at least two sorted, unique expected regimes are required")
        if not _SHA256.fullmatch(self.regime_classifier_sha256):
            raise RegimePerformanceError("regime classifier identity must be lowercase SHA-256")
        if not _SHA256.fullmatch(self.market_calendar_sha256):
            raise RegimePerformanceError("market calendar identity must be lowercase SHA-256")
        if type(self.minimum_sessions_per_regime) is not int or self.minimum_sessions_per_regime < 1:
            raise RegimePerformanceError("minimum_sessions_per_regime must be positive")
        if type(self.minimum_calendar_blocks) is not int or self.minimum_calendar_blocks < 2:
            raise RegimePerformanceError("minimum_calendar_blocks must be at least two")
        for name in ("maximum_single_session_positive_share", "maximum_calendar_block_positive_share"):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 < value <= 1:
                raise RegimePerformanceError(f"{name} must be finite and in (0, 1]")

    def digest(self) -> str:
        body = {
            "policy_id": self.policy_id,
            "frozen_at_utc": self.frozen_at_utc.astimezone(timezone.utc).isoformat(),
            "first_session": self.first_session.isoformat(),
            "last_session_exclusive": self.last_session_exclusive.isoformat(),
            "expected_session_dates": [value.isoformat() for value in self.expected_session_dates],
            "expected_regimes": list(self.expected_regimes),
            "regime_classifier_sha256": self.regime_classifier_sha256,
            "market_calendar_sha256": self.market_calendar_sha256,
            "minimum_sessions_per_regime": self.minimum_sessions_per_regime,
            "block_months": self.block_months,
            "minimum_calendar_blocks": self.minimum_calendar_blocks,
            "maximum_single_session_positive_share": self.maximum_single_session_positive_share,
            "maximum_calendar_block_positive_share": self.maximum_calendar_block_positive_share,
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RegimeNetSession:
    session_date: date
    regime: str
    regime_classifier_sha256: str
    net_return_after_costs: float
    source_sha256: str


def evaluate_regime_calendar_performance(*, policy: FrozenRegimeCalendarPolicy,
                                         sessions: tuple[RegimeNetSession, ...]) -> dict[str, object]:
    """Require exact frozen session coverage and report regime/block/day concentration.

    All returns are net of trading costs. The report is descriptive and never promotes a
    strategy; callers remain responsible for authenticating source snapshots and accounting.
    """
    if not isinstance(policy, FrozenRegimeCalendarPolicy) or not sessions:
        raise RegimePerformanceError("frozen policy and non-empty session evidence are required")
    dates = [row.session_date for row in sessions]
    if len(dates) != len(set(dates)):
        raise RegimePerformanceError("there must be exactly one net return per session date")
    if set(dates) != set(policy.expected_session_dates):
        missing = sorted(set(policy.expected_session_dates) - set(dates))
        extra = sorted(set(dates) - set(policy.expected_session_dates))
        raise RegimePerformanceError(f"frozen calendar coverage mismatch; missing={missing[:5]}, extra={extra[:5]}")
    if any(row.regime not in policy.expected_regimes
           or row.regime_classifier_sha256 != policy.regime_classifier_sha256
           for row in sessions):
        raise RegimePerformanceError("session regime labels must match the frozen classifier and regime catalog")
    if any(not _SHA256.fullmatch(row.source_sha256) for row in sessions):
        raise RegimePerformanceError("every session requires a source SHA-256")
    if any(not math.isfinite(row.net_return_after_costs) or row.net_return_after_costs <= -1
           for row in sessions):
        raise RegimePerformanceError("net returns must be finite and greater than -100 percent")

    ordered = sorted(sessions, key=lambda row: row.session_date)
    by_regime = {regime: [row.net_return_after_costs for row in ordered if row.regime == regime]
                 for regime in policy.expected_regimes}
    regime_report = {
        regime: {
            "sessions": len(values),
            "compounded_net_return": _compound(values),
            "mean_net_return": sum(values) / len(values) if values else None,
            "sample_sufficient": len(values) >= policy.minimum_sessions_per_regime,
        }
        for regime, values in by_regime.items()
    }

    anchor_month = policy.first_session.year * 12 + policy.first_session.month - 1
    block_values: dict[int, list[float]] = {}
    for row in ordered:
        month = row.session_date.year * 12 + row.session_date.month - 1
        block_index = (month - anchor_month) // policy.block_months
        block_values.setdefault(block_index, []).append(row.net_return_after_costs)
    blocks: list[dict[str, object]] = []
    for index, values in sorted(block_values.items()):
        month_number = (policy.first_session.year * 12 + policy.first_session.month - 1
                        + index * policy.block_months)
        blocks.append({
            "block_index": index,
            "block_id": f"{month_number // 12:04d}-{month_number % 12 + 1:02d}",
            "sessions": len(values),
            "compounded_net_return": _compound(values),
        })

    net_returns = [row.net_return_after_costs for row in ordered]
    regime_coverage = all(row["sample_sufficient"] for row in regime_report.values())
    blocks_sufficient = len(blocks) >= policy.minimum_calendar_blocks
    daily_share = _positive_share(net_returns)
    block_returns = [_compound(values) for _, values in sorted(block_values.items())]
    block_share = _positive_share(block_returns)
    concentration_reasons = []
    if daily_share > policy.maximum_single_session_positive_share:
        concentration_reasons.append("SINGLE_SESSION_CONCENTRATION")
    if block_share > policy.maximum_calendar_block_positive_share:
        concentration_reasons.append("CALENDAR_BLOCK_CONCENTRATION")
    weak_regimes = sorted(name for name, row in regime_report.items()
                          if row["sample_sufficient"] and float(row["compounded_net_return"] or 0) <= 0)
    if weak_regimes:
        concentration_reasons.append("NONPOSITIVE_MARKET_REGIME")
    total_return = _compound(net_returns)
    if not regime_coverage or not blocks_sufficient:
        status = "INSUFFICIENT_EVIDENCE"
    elif total_return <= 0:
        status = "NO_POSITIVE_NET_RETURN"
    elif concentration_reasons:
        status = "CONCENTRATED_OR_REGIME_FRAGILE"
    else:
        status = "DISTRIBUTED_ACROSS_REGIMES_AND_BLOCKS"
    body: dict[str, object] = {
        "schema": "fb.regime_calendar_performance.v1",
        "policy_sha256": policy.digest(),
        "regime_classifier_sha256": policy.regime_classifier_sha256,
        "market_calendar_sha256": policy.market_calendar_sha256,
        "session_count": len(ordered),
        "calendar_block_count": len(blocks),
        "total_compounded_net_return": total_return,
        "single_session_positive_pnl_share": daily_share,
        "calendar_block_positive_pnl_share": block_share,
        "status": status,
        "reasons": concentration_reasons,
        "underpowered_regimes": sorted(name for name, row in regime_report.items()
                                        if not row["sample_sufficient"]),
        "nonpositive_regimes": weak_regimes,
        "by_regime": regime_report,
        "by_calendar_block": blocks,
        "promotion_authorized": False,
        "source_authentication": "CALLER_SUPPLIED_HASHES_NOT_AUTHENTICATED_HERE",
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
