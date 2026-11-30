"""Conservative clustering of strategy candidates across five dependence dimensions."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

MAX_PROFILES = 512
MAX_PROFILE_ROWS = 100_000
MAX_PAIRWISE_WORK = 100_000_000


def _sha(value: str) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(char in "0123456789abcdef" for char in value))


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True, slots=True)
class DecisionBehavior:
    session_id: str
    instrument_id: str
    action: str
    exposure: float


@dataclass(frozen=True, slots=True)
class TradeRecord:
    instrument_id: str
    entry_session: str
    exit_session: str
    side: str


@dataclass(frozen=True, slots=True)
class SessionReturn:
    session_id: str
    net_return: float


@dataclass(frozen=True, slots=True)
class StrategySimilarityProfile:
    candidate_id: str
    semantic_trial_sha256: str
    input_feature_ids: tuple[str, ...]
    decisions: tuple[DecisionBehavior, ...]
    trades: tuple[TradeRecord, ...]
    sector_exposure: tuple[tuple[str, float], ...]
    net_returns: tuple[SessionReturn, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_id, str) or not self.candidate_id.strip():
            raise ValueError("candidate_id must be non-empty")
        if not _sha(self.semantic_trial_sha256):
            raise ValueError("semantic_trial_sha256 must be lowercase SHA-256")
        if not all(isinstance(rows, tuple) for rows in (
            self.input_feature_ids, self.decisions, self.trades, self.sector_exposure, self.net_returns,
        )):
            raise ValueError("similarity evidence collections must be immutable tuples")
        if any(len(rows) > MAX_PROFILE_ROWS for rows in (
            self.input_feature_ids, self.decisions, self.trades, self.sector_exposure, self.net_returns,
        )):
            raise ValueError("candidate similarity evidence exceeds per-profile resource bound")
        if any(not isinstance(value, str) or not value.strip() for value in self.input_feature_ids):
            raise ValueError("input feature IDs must be non-empty strings")
        if len(set(self.input_feature_ids)) != len(self.input_feature_ids):
            raise ValueError("input feature IDs must be unique")
        if any(not isinstance(row, DecisionBehavior)
               or any(not isinstance(value, str) or not value.strip()
                      for value in (row.session_id, row.instrument_id, row.action))
               or not _finite(row.exposure) for row in self.decisions):
            raise ValueError("decision behavior records must be typed and finite")
        decision_keys = [(row.session_id, row.instrument_id) for row in self.decisions]
        if len(decision_keys) != len(set(decision_keys)):
            raise ValueError("decision behavior keys must be unique")
        if any(not isinstance(row, TradeRecord)
               or any(not isinstance(value, str) or not value.strip()
                      for value in (row.instrument_id, row.entry_session, row.exit_session, row.side))
               for row in self.trades):
            raise ValueError("trade signatures must be typed and complete")
        if len(set(self.trades)) != len(self.trades):
            raise ValueError("trade signatures must be unique")
        if any(not isinstance(row, tuple) or len(row) != 2 or not isinstance(row[0], str)
               or not row[0].strip() or not _finite(row[1]) for row in self.sector_exposure):
            raise ValueError("sector exposure must contain finite named weights")
        if len({row[0] for row in self.sector_exposure}) != len(self.sector_exposure):
            raise ValueError("sector exposure keys must be unique")
        if any(not isinstance(row, SessionReturn)
               or not isinstance(row.session_id, str) or not row.session_id.strip()
               or not _finite(row.net_return) for row in self.net_returns):
            raise ValueError("net return records must be typed and finite")
        if len({row.session_id for row in self.net_returns}) != len(self.net_returns):
            raise ValueError("session return IDs must be unique")


@dataclass(frozen=True, slots=True)
class SimilarityThresholds:
    features: float = 0.80
    behavior: float = 0.90
    trades: float = 0.60
    sector: float = 0.80
    pnl: float = 0.80
    composite: float = 0.82

    def __post_init__(self) -> None:
        if any(not _finite(value) or not 0 <= value <= 1 for value in (
            self.features, self.behavior, self.trades, self.sector, self.pnl, self.composite,
        )):
            raise ValueError("similarity thresholds must be finite values in [0, 1]")


@dataclass(frozen=True, slots=True)
class PairSimilarity:
    left: str
    right: str
    exact_semantic_clone: bool
    feature_jaccard: float | None
    behavior_similarity: float | None
    trade_jaccard: float | None
    sector_similarity: float | None
    pnl_similarity: float | None
    pnl_correlation: float | None
    composite: float | None
    evidence_complete: bool
    dependent: bool


@dataclass(frozen=True, slots=True)
class SimilarityCluster:
    cluster_id: str
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SimilarityResult:
    pairs: tuple[PairSimilarity, ...]
    clusters: tuple[SimilarityCluster, ...]
    independent_candidate_count: int


def _jaccard(left: set[object], right: set[object]) -> float | None:
    if not left or not right:
        return None
    return len(left & right) / len(left | right)


def _behavior(left: StrategySimilarityProfile, right: StrategySimilarityProfile) -> float | None:
    if not left.decisions or not right.decisions:
        return None
    left_map = {(row.session_id, row.instrument_id): row for row in left.decisions}
    right_map = {(row.session_id, row.instrument_id): row for row in right.decisions}
    union = left_map.keys() | right_map.keys()
    common = left_map.keys() & right_map.keys()
    coverage = len(common) / len(union) if union else 0.0
    if not common:
        return 0.0
    scores = []
    for key in sorted(common):
        a, b = left_map[key], right_map[key]
        scale = max(1.0, abs(a.exposure), abs(b.exposure))
        exposure_similarity = max(0.0, 1 - abs(a.exposure - b.exposure) / scale)
        scores.append((1.0 if a.action == b.action else 0.0) * exposure_similarity)
    return math.fsum(scores) / len(scores) * coverage


def _sector_similarity(left: StrategySimilarityProfile, right: StrategySimilarityProfile) -> float | None:
    if not left.sector_exposure or not right.sector_exposure:
        return None
    a, b = dict(left.sector_exposure), dict(right.sector_exposure)
    sectors = a.keys() | b.keys()
    common = a.keys() & b.keys()
    coverage = len(common) / len(sectors) if sectors else 0.0
    norm_a = math.sqrt(math.fsum(a.get(key, 0.0) ** 2 for key in sectors))
    norm_b = math.sqrt(math.fsum(b.get(key, 0.0) ** 2 for key in sectors))
    if norm_a == 0 and norm_b == 0:
        cosine = 1.0
    elif norm_a == 0 or norm_b == 0:
        cosine = 0.0
    else:
        cosine = math.fsum(a.get(key, 0.0) * b.get(key, 0.0) for key in sectors) / (norm_a * norm_b)
    return max(0.0, min(1.0, (cosine + 1) / 2)) * coverage


def _pnl_similarity(left: StrategySimilarityProfile, right: StrategySimilarityProfile) -> tuple[float | None, float | None]:
    if not left.net_returns or not right.net_returns:
        return None, None
    a = {row.session_id: row.net_return for row in left.net_returns}
    b = {row.session_id: row.net_return for row in right.net_returns}
    common = sorted(a.keys() & b.keys())
    coverage = len(common) / len(a.keys() | b.keys())
    if len(common) < 2:
        return None, None
    x = [a[key] for key in common]
    y = [b[key] for key in common]
    mean_x, mean_y = math.fsum(x) / len(x), math.fsum(y) / len(y)
    dx, dy = [value - mean_x for value in x], [value - mean_y for value in y]
    denom = math.sqrt(math.fsum(value * value for value in dx) * math.fsum(value * value for value in dy))
    correlation = None if denom == 0 else max(
        -1.0, min(1.0, math.fsum(u * v for u, v in zip(dx, dy, strict=True)) / denom)
    )
    scale = max(max(abs(value) for value in (*x, *y)), 1e-12)
    path_similarity = max(0.0, 1 - math.fsum(abs(u - v) for u, v in zip(x, y, strict=True)) / len(x) / scale)
    correlation_similarity = path_similarity if correlation is None else (correlation + 1) / 2
    return ((correlation_similarity + path_similarity) / 2 * coverage), correlation


def compare_profiles(
    left: StrategySimilarityProfile,
    right: StrategySimilarityProfile,
    thresholds: SimilarityThresholds = SimilarityThresholds(),
) -> PairSimilarity:
    """Compare candidates; exact semantic clones are dependent even with sparse outcomes."""
    exact = left.semantic_trial_sha256 == right.semantic_trial_sha256
    features = _jaccard(set(left.input_feature_ids), set(right.input_feature_ids))
    behavior = _behavior(left, right)
    trades = _jaccard(set(left.trades), set(right.trades))
    sector = _sector_similarity(left, right)
    pnl, correlation = _pnl_similarity(left, right)
    dimensions = (features, behavior, trades, sector, pnl)
    complete = all(value is not None for value in dimensions)
    composite = math.fsum(value for value in dimensions if value is not None) / 5 if complete else None
    meets_each = complete and all(value is not None and value >= threshold for value, threshold in zip(
        dimensions, (thresholds.features, thresholds.behavior, thresholds.trades,
                     thresholds.sector, thresholds.pnl), strict=True,
    ))
    dependent = exact or bool(meets_each and composite is not None and composite >= thresholds.composite)
    return PairSimilarity(left.candidate_id, right.candidate_id, exact, features, behavior, trades,
                          sector, pnl, correlation, composite, complete, dependent)


def cluster_similar_strategies(
    profiles: tuple[StrategySimilarityProfile, ...],
    thresholds: SimilarityThresholds = SimilarityThresholds(),
) -> SimilarityResult:
    """Build deterministic complete-linkage clusters; missing dimensions never imply similarity."""
    if not isinstance(profiles, tuple) or any(not isinstance(row, StrategySimilarityProfile) for row in profiles):
        raise ValueError("profiles must be an immutable tuple of typed strategy profiles")
    if len({row.candidate_id for row in profiles}) != len(profiles):
        raise ValueError("candidate IDs must be unique")
    if len(profiles) > MAX_PROFILES:
        raise ValueError(f"candidate set exceeds pairwise clustering bound ({MAX_PROFILES})")
    evidence_rows = sum(len(row.input_feature_ids) + len(row.decisions) + len(row.trades)
                        + len(row.sector_exposure) + len(row.net_returns) for row in profiles)
    if max(0, len(profiles) - 1) * evidence_rows > MAX_PAIRWISE_WORK:
        raise ValueError("candidate evidence exceeds pairwise clustering work budget; reduce profile window")
    ordered = tuple(sorted(profiles, key=lambda row: row.candidate_id))
    pairs = tuple(compare_profiles(ordered[i], ordered[j], thresholds)
                  for i in range(len(ordered)) for j in range(i + 1, len(ordered)))
    pair_map = {(pair.left, pair.right): pair for pair in pairs}
    groups: list[tuple[str, ...]] = [(row.candidate_id,) for row in ordered]

    def pair_dependent(left_id: str, right_id: str) -> bool:
        key = (left_id, right_id) if left_id < right_id else (right_id, left_id)
        return pair_map[key].dependent

    while True:
        merges: list[tuple[float, tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = []
        for i, left_group in enumerate(groups):
            for right_group in groups[i + 1:]:
                cross = [(a, b) for a in left_group for b in right_group]
                if all(pair_dependent(a, b) for a, b in cross):
                    strengths = []
                    for a, b in cross:
                        pair_key = (a, b) if a < b else (b, a)
                        pair = pair_map[pair_key]
                        strengths.append(1.0 if pair.exact_semantic_clone else float(pair.composite or 0.0))
                    merged = tuple(sorted((*left_group, *right_group)))
                    merges.append((min(strengths), left_group, right_group, merged))
        if not merges:
            break
        _, left_group, right_group, merged = sorted(merges, key=lambda item: (-item[0], item[3]))[0]
        groups.remove(left_group)
        groups.remove(right_group)
        groups.append(merged)
        groups.sort()

    clusters = []
    for members in sorted((group for group in groups if len(group) > 1)):
        digest = hashlib.sha256(json.dumps(members, separators=(",", ":")).encode()).hexdigest()[:16]
        clusters.append(SimilarityCluster(f"sc-{digest}", members))
    independent = len(ordered) - sum(len(cluster.members) - 1 for cluster in clusters)
    return SimilarityResult(pairs, tuple(clusters), independent)


__all__ = [
    "DecisionBehavior", "PairSimilarity", "SessionReturn", "SimilarityCluster", "SimilarityResult",
    "SimilarityThresholds", "StrategySimilarityProfile", "TradeRecord", "cluster_similar_strategies",
    "compare_profiles",
]
