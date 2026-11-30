"""Read-only, preregistration-bound comparison of two registered policy artifacts."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .policy_registry import PolicyRegistry, PolicyRegistryError


class PolicyComparisonError(ValueError):
    """Policy comparison inputs or registry evidence are invalid."""


_HEX = frozenset("0123456789abcdef")
_TOP_KEYS = {"schema", "champion_id", "challenger_id", "protocol", "sessions"}
_PROTOCOL_KEYS = {"expected_sessions", "cost_schedule_sha256", "refusal_rules_sha256",
                  "expected_block_length", "resamples", "seed", "minimum_sessions",
                  "confidence_level"}


def _digest(value: object, name: str) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise PolicyComparisonError(f"{name} must be a lowercase SHA-256")
    return value


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyComparisonError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise PolicyComparisonError(f"{name} must be a finite number")
    return result


def compare_registered_policies(registry_path: Path, comparison_path: Path) -> dict[str, Any]:
    """Return reproducible paired net-return deltas and block-bootstrap uncertainty.

    The comparison JSON is an immutable, hashed input to this report. CASH days remain
    zero-return observations; unresolved days remain visible but are excluded from paired
    inference. The report never changes registry state or authorizes policy promotion.
    """
    try:
        raw = Path(comparison_path).read_bytes()
        payload = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyComparisonError(f"cannot read comparison JSON: {exc}") from exc
    if not isinstance(payload, dict) or set(payload) != _TOP_KEYS:
        raise PolicyComparisonError("comparison input must contain exactly the versioned top-level fields")
    if payload["schema"] != "fb.policy-comparison-input.v1":
        raise PolicyComparisonError("unsupported policy comparison input schema")
    champion_id, challenger_id = payload["champion_id"], payload["challenger_id"]
    if (not isinstance(champion_id, str) or not champion_id.strip()
            or not isinstance(challenger_id, str) or not challenger_id.strip()
            or champion_id == challenger_id):
        raise PolicyComparisonError("distinct champion and challenger policy IDs are required")
    protocol = payload["protocol"]
    if not isinstance(protocol, dict) or set(protocol) != _PROTOCOL_KEYS:
        raise PolicyComparisonError("comparison protocol fields are missing or unexpected")
    expected_raw = protocol["expected_sessions"]
    if not isinstance(expected_raw, list) or len(expected_raw) < 2 or not all(
            isinstance(item, str) for item in expected_raw):
        raise PolicyComparisonError("protocol must freeze at least two expected session dates")
    try:
        expected_sessions = [date.fromisoformat(item) for item in expected_raw]
    except ValueError as exc:
        raise PolicyComparisonError("protocol session dates must use YYYY-MM-DD") from exc
    if expected_sessions != sorted(set(expected_sessions)):
        raise PolicyComparisonError("protocol session dates must be unique and chronological")
    cost_hash = _digest(protocol["cost_schedule_sha256"], "cost schedule")
    refusal_hash = _digest(protocol["refusal_rules_sha256"], "refusal rules")
    block_length = _number(protocol["expected_block_length"], "expected block length")
    confidence = _number(protocol["confidence_level"], "confidence level")
    resamples, seed, minimum_sessions = (protocol["resamples"], protocol["seed"],
                                         protocol["minimum_sessions"])
    if not 1 <= block_length <= len(expected_sessions):
        raise PolicyComparisonError("expected block length must fit the frozen session cohort")
    if type(resamples) is not int or resamples < 200 or type(seed) is not int:
        raise PolicyComparisonError("resamples must be >= 200 and seed must be an integer")
    if type(minimum_sessions) is not int or minimum_sessions < 2:
        raise PolicyComparisonError("minimum sessions must be at least two")
    if not 0.90 <= confidence < 1:
        raise PolicyComparisonError("confidence level must be in [0.90, 1)")
    protocol_sha256 = hashlib.sha256(json.dumps(
        protocol, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    rows = payload["sessions"]
    if not isinstance(rows, list) or len(rows) != len(expected_sessions):
        raise PolicyComparisonError("comparison must contain every frozen session exactly once")
    differences: list[float] = []
    champion_returns: list[float] = []
    challenger_returns: list[float] = []
    unresolved: list[str] = []
    provenance: list[dict[str, object]] = []
    for expected_day, row in zip(expected_sessions, rows, strict=True):
        if not isinstance(row, dict) or set(row) != {
                "session", "market_snapshot_sha256", "champion", "challenger"}:
            raise PolicyComparisonError("each session must bind shared market and both source records")
        if row["session"] != expected_day.isoformat():
            raise PolicyComparisonError("session rows must exactly match the frozen chronological cohort")
        snapshot_hash = _digest(row["market_snapshot_sha256"], "market snapshot")
        side_values: list[tuple[str, float | None, str]] = []
        for side in ("champion", "challenger"):
            value = row[side]
            if not isinstance(value, dict) or set(value) != {"outcome", "net_return", "source_sha256"}:
                raise PolicyComparisonError(f"{side} session outcome is malformed")
            source_hash = _digest(value["source_sha256"], f"{side} source")
            outcome, net_return = value["outcome"], value["net_return"]
            if outcome == "UNRESOLVED":
                if net_return is not None:
                    raise PolicyComparisonError("unresolved outcomes must not contain an invented return")
                parsed_return = None
                unresolved.append(expected_day.isoformat())
            elif outcome in {"CASH", "CLOSED"}:
                parsed_return = _number(net_return, f"{side} net return")
                if outcome == "CASH" and parsed_return != 0:
                    raise PolicyComparisonError("cash-day return must be exactly zero")
            else:
                raise PolicyComparisonError("outcome must be CLOSED, CASH or UNRESOLVED")
            side_values.append((outcome, parsed_return, source_hash))
        provenance.append({"session": expected_day.isoformat(),
                           "market_snapshot_sha256": snapshot_hash,
                           "champion_source_sha256": side_values[0][2],
                           "challenger_source_sha256": side_values[1][2],
                           "champion_outcome": side_values[0][0],
                           "champion_net_return": side_values[0][1],
                           "challenger_outcome": side_values[1][0],
                           "challenger_net_return": side_values[1][1]})
        if side_values[0][1] is None or side_values[1][1] is None:
            continue
        champion_return, challenger_return = side_values[0][1], side_values[1][1]
        assert champion_return is not None and challenger_return is not None
        champion_returns.append(champion_return)
        challenger_returns.append(challenger_return)
        differences.append(challenger_return - champion_return)

    if not differences:
        raise PolicyComparisonError("no fully resolved paired sessions are available")
    if not Path(registry_path).is_file():
        raise PolicyComparisonError("policy registry database does not exist")
    registry = PolicyRegistry(Path(registry_path))
    try:
        if not registry.verify():
            raise PolicyComparisonError("policy registry hash chain or immutable artifact verification failed")
        artifacts: dict[str, dict[str, object]] = {}
        artifact_hashes: dict[str, str] = {}
        current_status: dict[str, str] = {}
        registry_events: dict[str, tuple[dict[str, object], ...]] = {}
        for policy_id in (champion_id, challenger_id):
            artifact_body = registry.artifact(policy_id)
            if artifact_body.get("evaluation_protocol_sha256") != protocol_sha256:
                raise PolicyComparisonError("protocol digest differs from a registered policy artifact")
            artifacts[policy_id] = artifact_body
            artifact_hashes[policy_id] = hashlib.sha256(json.dumps(
                artifact_body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
            current_status[policy_id] = registry.status(policy_id)
            registry_events[policy_id] = registry.events(policy_id)
    except PolicyRegistryError as exc:
        raise PolicyComparisonError(f"policy registry evidence lookup failed: {exc}") from exc
    finally:
        registry.close()

    values = np.asarray(differences, dtype=float)
    mean_delta = float(values.mean())
    n = len(values)
    interval: list[float] | None = None
    interval_status = "PASS"
    if n < 2 or block_length > n:
        interval_status = "INSUFFICIENT_PAIRED_SESSIONS_FOR_BLOCK_BOOTSTRAP"
    else:
        rng = np.random.default_rng(seed)
        bootstrap = np.empty(resamples, dtype=float)
        restart_probability = 1.0 / block_length
        for sample_index in range(resamples):
            indices = np.empty(n, dtype=np.int64)
            indices[0] = rng.integers(n)
            for index in range(1, n):
                indices[index] = (rng.integers(n) if rng.random() < restart_probability
                                  else (indices[index - 1] + 1) % n)
            bootstrap[sample_index] = float(values[indices].mean())
        alpha = 1.0 - confidence
        interval = [float(np.quantile(bootstrap, alpha / 2)),
                    float(np.quantile(bootstrap, 1 - alpha / 2))]
    body: dict[str, Any] = {
        "schema": "fb.policy-comparison-report.v1",
        "registry_path": str(Path(registry_path)),
        "registry_verified": True,
        "champion_id": champion_id,
        "challenger_id": challenger_id,
        "policy_status": current_status,
        "policy_artifact_sha256": artifact_hashes,
        "policy_artifacts": artifacts,
        "policy_registry_events": registry_events,
        "protocol_sha256": protocol_sha256,
        "cost_schedule_sha256": cost_hash,
        "refusal_rules_sha256": refusal_hash,
        "expected_sessions": len(expected_sessions),
        "paired_sessions": n,
        "unresolved_sessions": sorted(set(unresolved)),
        "mean_champion_net_return": float(np.mean(champion_returns)),
        "mean_challenger_net_return": float(np.mean(challenger_returns)),
        "mean_paired_net_return_delta": mean_delta,
        "confidence_level": confidence,
        "paired_delta_confidence_interval": interval,
        "confidence_interval_status": interval_status,
        "interval_method": "STATIONARY_BLOCK_BOOTSTRAP_PERCENTILE",
        "expected_block_length": block_length,
        "resamples": resamples,
        "seed": seed,
        "minimum_sessions": minimum_sessions,
        "minimum_sessions_met": n >= minimum_sessions,
        "promotion_allowed": False,
        "session_provenance": provenance,
        "comparison_input_sha256": hashlib.sha256(raw).hexdigest(),
        "interpretation": "descriptive evidence only; no multiplicity correction, promotion, or trading authorization",
    }
    body["report_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return body
