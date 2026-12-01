"""Optimization-only receipts; never convert training metrics into market claims."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass


class TrainingProgressError(ValueError):
    """Invalid training-optimization progress evidence."""


@dataclass(frozen=True, slots=True)
class OptimizationPoint:
    step: int
    objective: float


@dataclass(frozen=True, slots=True)
class TrainingProgressReceipt:
    algorithm: str
    dataset_sha256: str
    objective_name: str
    direction: str
    points: tuple[OptimizationPoint, ...]
    initial_objective: float
    final_objective: float
    optimization_improved: bool
    interpretation: str
    market_performance_claimed: bool
    promotion_authorized: bool
    receipt_sha256: str


def record_optimization_progress(*, algorithm: str, dataset_sha256: str,
                                  objective_name: str,
                                  direction: str = "MINIMIZE",
                                  points: tuple[OptimizationPoint, ...]
                                  ) -> TrainingProgressReceipt:
    """Record objective movement with hard-coded non-market interpretation."""
    if not isinstance(algorithm, str) or not algorithm.strip() or not isinstance(objective_name, str) or not objective_name.strip():
        raise TrainingProgressError("algorithm and objective identities are required")
    if direction not in {"MINIMIZE", "MAXIMIZE"}:
        raise TrainingProgressError("direction must be MINIMIZE or MAXIMIZE")
    if (not isinstance(dataset_sha256, str) or len(dataset_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in dataset_sha256)):
        raise TrainingProgressError("dataset identity must be lowercase SHA-256")
    if not isinstance(points, tuple) or len(points) < 2:
        raise TrainingProgressError("at least two ordered optimization points are required")
    previous = -1
    for point in points:
        if not isinstance(point, OptimizationPoint) or type(point.step) is not int or point.step <= previous:
            raise TrainingProgressError("optimization step identities must strictly increase")
        if (isinstance(point.objective, bool) or not isinstance(point.objective, (int, float))
                or not math.isfinite(point.objective)):
            raise TrainingProgressError("optimization objective values must be finite")
        previous = point.step
    initial, final = points[0].objective, points[-1].objective
    body = {"schema": "fb.learning.optimization_progress.v1", "algorithm": algorithm,
            "dataset_sha256": dataset_sha256, "objective_name": objective_name,
            "direction": direction,
            "points": [[point.step, point.objective] for point in points],
            "interpretation": "OPTIMIZATION_PROGRESS_ONLY",
            "market_performance_claimed": False, "promotion_authorized": False}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    improved = final < initial if direction == "MINIMIZE" else final > initial
    return TrainingProgressReceipt(algorithm, dataset_sha256, objective_name, direction, points,
                                   initial, final, improved,
                                   "OPTIMIZATION_PROGRESS_ONLY", False, False, digest)


__all__ = ["OptimizationPoint", "TrainingProgressError", "TrainingProgressReceipt",
           "record_optimization_progress"]
