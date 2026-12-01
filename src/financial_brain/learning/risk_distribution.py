"""Small distributional-return and empirical tail-risk research primitives.

These functions provide deterministic contracts for offline research. They do not
train a critic, establish episode independence, or authorize a trading policy.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence


class DistributionalRiskError(ValueError):
    """Invalid distributional-return or tail-risk input."""


def quantile_bellman_targets(
    reward: float,
    bootstrap_quantiles: Sequence[float],
    *,
    gamma: float,
    terminal: bool = False,
    bounds: tuple[float, float] | None = None,
) -> tuple[float, ...]:
    """Return sorted clipped distributional Bellman targets for one transition."""
    if not math.isfinite(reward) or not math.isfinite(gamma) or not 0 <= gamma <= 1:
        raise DistributionalRiskError("reward must be finite and gamma in [0, 1]")
    if terminal:
        if bootstrap_quantiles:
            raise DistributionalRiskError("terminal targets cannot include bootstrap quantiles")
        values: tuple[float, ...] = (reward,)
    else:
        if not bootstrap_quantiles or any(not math.isfinite(x) for x in bootstrap_quantiles):
            raise DistributionalRiskError("nonterminal targets need finite bootstrap quantiles")
        values = tuple(sorted(reward + gamma * x for x in bootstrap_quantiles))
    if bounds is not None:
        low, high = bounds
        if not math.isfinite(low) or not math.isfinite(high) or low > high:
            raise DistributionalRiskError("bounds must be finite and ordered")
        values = tuple(min(high, max(low, x)) for x in values)
    return values


def quantile_huber_loss(
    predicted: Sequence[float], target: Sequence[float], *,
    quantile_levels: Sequence[float], huber_kappa: float = 1.0,
) -> float:
    """Mean pairwise quantile-Huber loss with explicit quantile levels."""
    if not predicted or not target or len(predicted) != len(quantile_levels):
        raise DistributionalRiskError("predictions, targets and quantile levels must be non-empty and aligned")
    if any(not math.isfinite(x) for x in (*predicted, *target, *quantile_levels)):
        raise DistributionalRiskError("quantile inputs must be finite")
    if any(not 0 < tau < 1 for tau in quantile_levels):
        raise DistributionalRiskError("quantile levels must be in (0, 1)")
    if not math.isfinite(huber_kappa) or huber_kappa <= 0:
        raise DistributionalRiskError("Huber kappa must be positive and finite")
    losses: list[float] = []
    for tau, estimate in zip(quantile_levels, predicted):
        for observed in target:
            error = observed - estimate
            absolute = abs(error)
            huber = 0.5 * error * error if absolute <= huber_kappa else huber_kappa * (absolute - 0.5 * huber_kappa)
            losses.append(abs(tau - (1.0 if error < 0 else 0.0)) * huber / huber_kappa)
    return sum(losses) / len(losses)


@dataclass(frozen=True, slots=True)
class TailRiskEstimate:
    """Episode-bootstrap CVaR estimate; positive values denote loss."""

    var_loss: float
    cvar_loss: float
    lower_cvar_loss: float
    upper_cvar_loss: float
    episode_count: int
    tail_episode_count: int
    confidence: float
    method: str = "episode_iid_bootstrap"
    caveat: str = "Interval assumes exchangeable episodes; it does not correct regime dependence."


@dataclass(frozen=True, slots=True)
class ChronologicalPortfolioEpisode:
    """One completed portfolio episode with reconciled net return and session identity."""

    session_date: date
    net_return: float
    regime: str
    source_sha256: str | None = None

    def __post_init__(self) -> None:
        if type(self.session_date) is not date:
            raise DistributionalRiskError("portfolio episode needs a session date")
        if isinstance(self.net_return, bool) or not isinstance(self.net_return, (int, float)) or not math.isfinite(self.net_return):
            raise DistributionalRiskError("portfolio net return must be finite")
        if self.net_return < -1:
            raise DistributionalRiskError("portfolio return cannot lose more than 100 percent")
        if not isinstance(self.regime, str) or not self.regime.strip():
            raise DistributionalRiskError("episode regime identity is required; use UNKNOWN if unavailable")
        if (self.source_sha256 is not None and
                (not isinstance(self.source_sha256, str) or len(self.source_sha256) != 64
                 or any(char not in "0123456789abcdef" for char in self.source_sha256))):
            raise DistributionalRiskError("episode source hash must be lowercase SHA-256")


def portfolio_episodes_from_risk_report(report: dict[str, object]) -> tuple[ChronologicalPortfolioEpisode, ...]:
    """Extract source-bound net portfolio episodes from the canonical runner risk report."""
    if not isinstance(report, dict) or report.get("schema") != "fb.long_horizon_portfolio_risk.v1":
        raise DistributionalRiskError("canonical long-horizon portfolio risk report is required")
    digest = report.get("report_sha256")
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    expected_digest = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    if not isinstance(digest, str) or digest != expected_digest:
        raise DistributionalRiskError("long-horizon risk report digest is invalid")
    evidence = report.get("input_evidence")
    if (not isinstance(evidence, list) or type(report.get("sessions")) is not int
            or report.get("sessions") != len(evidence)):
        raise DistributionalRiskError("risk report lacks one input evidence row per portfolio session")
    episodes: list[ChronologicalPortfolioEpisode] = []
    for row in evidence:
        if not isinstance(row, dict):
            raise DistributionalRiskError("risk report session evidence must be objects")
        ids, hashes, availability = (row.get("source_ids"), row.get("source_sha256"),
                                     row.get("source_available_at_utc"))
        if (not isinstance(ids, dict) or not isinstance(hashes, dict)
                or not isinstance(availability, dict) or set(ids) != set(hashes)
                or set(ids) != set(availability)):
            raise DistributionalRiskError("risk report session source evidence is missing")
        if any(not isinstance(source_id, str) or not source_id.strip() for source_id in ids.values()):
            raise DistributionalRiskError("risk report contains malformed input source IDs")
        report_hash = hashes.get("paper_session_report")
        report_id = ids.get("paper_session_report")
        if (not isinstance(report_id, str) or not report_id.strip()
                or not isinstance(report_hash, str) or len(report_hash) != 64):
            raise DistributionalRiskError("risk report row is not bound to a paper session report")
        if any(not isinstance(source, str) or len(source) != 64
               or any(char not in "0123456789abcdef" for char in source)
               for source in hashes.values()):
            raise DistributionalRiskError("risk report contains malformed input source hashes")
        for available_at in availability.values():
            if not isinstance(available_at, str):
                raise DistributionalRiskError("risk report source availability timestamps are malformed")
            try:
                instant = datetime.fromisoformat(available_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise DistributionalRiskError("risk report source availability timestamp is malformed") from exc
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise DistributionalRiskError("risk report source availability timestamp lacks timezone")
        try:
            session_value = row["session"]
            raw_return = row["net_return"]
            if (not isinstance(session_value, str) or isinstance(raw_return, bool)
                    or not isinstance(raw_return, (int, float)) or not math.isfinite(raw_return)):
                raise ValueError("invalid session date or net return")
            session_date = date.fromisoformat(session_value)
            net_return = float(raw_return)
        except (KeyError, TypeError, ValueError) as exc:
            raise DistributionalRiskError("risk report session date or net return is malformed") from exc
        episodes.append(ChronologicalPortfolioEpisode(
            session_date, net_return, "UNKNOWN", report_hash))
    dates = tuple(row.session_date for row in episodes)
    if dates != tuple(sorted(set(dates))):
        raise DistributionalRiskError("risk report portfolio sessions must be unique and chronological")
    return tuple(episodes)


def build_distributional_path_targets(
    episodes: Sequence[ChronologicalPortfolioEpisode], *,
    horizons_sessions: Sequence[int] = (1, 5, 20),
    quantile_levels: Sequence[float] = (0.05, 0.25, 0.50, 0.75, 0.95),
    tail_probability: float = 0.05,
    catastrophic_loss_fraction: float = 0.20,
    minimum_paths: int = 20,
) -> dict[str, object]:
    """Derive net-return quantile, downside and catastrophic path targets.

    Windows compound consecutive, after-cost portfolio episodes without shuffling their
    chronology. Overlapping windows are dependent; ``evidence_status`` remains
    INSUFFICIENT until each horizon has the configured minimum path count. These targets
    define a research target distribution and do not train or authorize an agent.
    """
    if (not isinstance(episodes, Sequence) or isinstance(episodes, (str, bytes))
            or any(not isinstance(row, ChronologicalPortfolioEpisode) for row in episodes)):
        raise DistributionalRiskError("typed chronological portfolio episodes are required")
    dates = tuple(row.session_date for row in episodes)
    if not episodes or dates != tuple(sorted(set(dates))):
        raise DistributionalRiskError("portfolio episodes must be non-empty and strictly chronological")
    if any(row.source_sha256 is None for row in episodes):
        raise DistributionalRiskError("distributional path targets require hash-bound episode evidence")
    horizons = tuple(horizons_sessions)
    if (not horizons or any(type(value) is not int or value <= 0 or value > len(episodes)
                            for value in horizons)
            or tuple(sorted(set(horizons))) != horizons):
        raise DistributionalRiskError("path horizons must be unique, ordered and covered by episode history")
    levels = tuple(quantile_levels)
    if (not levels or any(isinstance(value, bool) or not isinstance(value, (int, float))
                          or not math.isfinite(value) or not 0 < value < 1 for value in levels)
            or tuple(sorted(set(levels))) != levels):
        raise DistributionalRiskError("quantile levels must be unique, ordered fractions in (0, 1)")
    if (not math.isfinite(tail_probability) or not 0 < tail_probability < 0.5
            or not math.isfinite(catastrophic_loss_fraction)
            or not 0 < catastrophic_loss_fraction < 1
            or type(minimum_paths) is not int or minimum_paths < 1):
        raise DistributionalRiskError("tail, catastrophe and minimum-path limits are invalid")

    targets: list[dict[str, object]] = []
    for horizon in horizons:
        paths: list[tuple[float, int, int]] = []
        for start in range(len(episodes) - horizon + 1):
            value = math.prod(1 + row.net_return for row in episodes[start:start + horizon]) - 1
            if not math.isfinite(value):
                raise DistributionalRiskError("compounded portfolio path return is non-finite")
            paths.append((value, start, start + horizon - 1))
        ordered_returns = sorted(path[0] for path in paths)
        tail_count = max(1, math.ceil(tail_probability * len(paths)))
        downside = max(0.0, -sum(ordered_returns[:tail_count]) / tail_count)
        catastrophic = [path for path in paths if path[0] <= -catastrophic_loss_fraction]
        quantiles = [{
            "level": level,
            "net_return": ordered_returns[max(0, math.ceil(level * len(ordered_returns)) - 1)],
        } for level in levels]
        catastrophic_rows = [{
            "start_session": episodes[start].session_date.isoformat(),
            "end_session": episodes[end].session_date.isoformat(),
            "net_return": value,
            "input_source_sha256": [episodes[index].source_sha256 for index in range(start, end + 1)],
        } for value, start, end in catastrophic]
        targets.append({
            "horizon_sessions": horizon,
            "path_count": len(paths),
            "evidence_status": "SUFFICIENT" if len(paths) >= minimum_paths else "INSUFFICIENT",
            "quantile_targets": quantiles,
            "downside_cvar_loss_fraction": downside,
            "tail_probability": tail_probability,
            "catastrophic_loss_threshold_fraction": catastrophic_loss_fraction,
            "catastrophic_path_count": len(catastrophic),
            "catastrophic_path_fraction": len(catastrophic) / len(paths),
            "catastrophic_paths": catastrophic_rows,
        })
    report: dict[str, object] = {
        "schema": "fb.learning.distributional_portfolio_path_targets.v1",
        "episode_count": len(episodes),
        "episode_source_sha256": [row.source_sha256 for row in episodes],
        "regime_coverage": {name: sum(row.regime == name for row in episodes)
                            for name in sorted({row.regime for row in episodes})},
        "horizons": targets,
        "interpretation": "Overlapping chronological windows are dependent; targets are research evidence, not an agent authorization.",
    }
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    return report


def _cvar_loss(episode_net_returns: Sequence[float], tail_probability: float) -> tuple[float, float, int]:
    ordered_losses = sorted((-value for value in episode_net_returns), reverse=True)
    count = max(1, math.ceil(tail_probability * len(ordered_losses)))
    return ordered_losses[count - 1], sum(ordered_losses[:count]) / count, count


def episode_cvar_with_uncertainty(
    episode_net_returns: Sequence[float], *, tail_probability: float = 0.05,
    confidence: float = 0.95, bootstrap_samples: int = 2000, seed: int = 0,
) -> TailRiskEstimate:
    """Estimate loss VaR/CVaR and an episode-resampling percentile interval.

    Input values must be realized *net* portfolio returns per completed episode.
    At least 20 episodes and 2 tail episodes are required to avoid false precision.
    """
    if any(not math.isfinite(x) for x in episode_net_returns):
        raise DistributionalRiskError("episode net returns must be finite")
    if not 0 < tail_probability < 0.5 or not 0 < confidence < 1:
        raise DistributionalRiskError("tail probability and confidence must be in valid open intervals")
    if bootstrap_samples < 200 or seed < 0:
        raise DistributionalRiskError("at least 200 bootstrap samples and a non-negative seed are required")
    n = len(episode_net_returns)
    tail_n = math.ceil(tail_probability * n)
    if n < 20 or tail_n < 2:
        raise DistributionalRiskError("at least 20 episodes and 2 empirical tail episodes are required")
    var_loss, cvar_loss, _ = _cvar_loss(episode_net_returns, tail_probability)
    rng = random.Random(seed)
    bootstrap_cvar = []
    for _ in range(bootstrap_samples):
        sample = [episode_net_returns[rng.randrange(n)] for _ in range(n)]
        bootstrap_cvar.append(_cvar_loss(sample, tail_probability)[1])
    bootstrap_cvar.sort()
    tail = (1.0 - confidence) / 2.0
    low_index = min(bootstrap_samples - 1, math.floor(tail * bootstrap_samples))
    high_index = min(bootstrap_samples - 1, math.ceil((1.0 - tail) * bootstrap_samples) - 1)
    return TailRiskEstimate(var_loss, cvar_loss, bootstrap_cvar[low_index], bootstrap_cvar[high_index],
                            n, tail_n, confidence)


def chronological_block_cvar_with_uncertainty(
    episodes: Sequence[ChronologicalPortfolioEpisode], *, tail_probability: float = 0.05,
    confidence: float = 0.95, bootstrap_samples: int = 2000,
    block_size: int = 5, seed: int = 0,
) -> TailRiskEstimate:
    """Estimate portfolio CVaR with circular moving blocks over chronological sessions.

    Regime labels remain attached to episode records for provenance, while block
    resampling retains local serial structure. This method does not claim to
    eliminate long-memory or regime-switching bias.
    """
    if not isinstance(episodes, Sequence) or isinstance(episodes, (str, bytes)):
        raise DistributionalRiskError("chronological typed episode sequence is required")
    if any(not isinstance(row, ChronologicalPortfolioEpisode) for row in episodes):
        raise DistributionalRiskError("all episodes must be typed portfolio episode records")
    dates = tuple(row.session_date for row in episodes)
    if tuple(sorted(set(dates))) != dates:
        raise DistributionalRiskError("episode session dates must be unique and strictly chronological")
    n = len(episodes)
    tail_n = math.ceil(tail_probability * n)
    if (not 0 < tail_probability < 0.5 or not 0 < confidence < 1
            or type(bootstrap_samples) is not int or bootstrap_samples < 200
            or type(block_size) is not int or block_size < 2 or block_size > n
            or type(seed) is not int or seed < 0 or n < 30 or tail_n < 2):
        raise DistributionalRiskError("invalid tail/bootstrap inputs; require 30 episodes, 2 tail points, and valid blocks")
    returns = tuple(row.net_return for row in episodes)
    var_loss, cvar_loss, _ = _cvar_loss(returns, tail_probability)
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(bootstrap_samples):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(returns[(start + offset) % n] for offset in range(block_size))
        estimates.append(_cvar_loss(sample[:n], tail_probability)[1])
    estimates.sort()
    tail = (1.0 - confidence) / 2.0
    low_index = min(bootstrap_samples - 1, math.floor(tail * bootstrap_samples))
    high_index = min(bootstrap_samples - 1, math.ceil((1.0 - tail) * bootstrap_samples) - 1)
    regimes = sorted({row.regime for row in episodes})
    return TailRiskEstimate(var_loss, cvar_loss, estimates[low_index], estimates[high_index],
                            n, tail_n, confidence, method=f"circular_moving_block:{block_size}",
                            caveat=f"Chronological block bootstrap over {len(regimes)} supplied regimes; regime labels are not stratified and long-memory bias remains.")


__all__ = ["ChronologicalPortfolioEpisode", "DistributionalRiskError", "TailRiskEstimate",
           "build_distributional_path_targets", "chronological_block_cvar_with_uncertainty",
           "episode_cvar_with_uncertainty", "portfolio_episodes_from_risk_report",
           "quantile_bellman_targets", "quantile_huber_loss"]
