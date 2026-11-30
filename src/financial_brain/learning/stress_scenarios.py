"""Versioned historical-block stress scenarios with transparent perturbations."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Mapping

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
SCENARIO_KINDS = ("HISTORICAL", "CRASH", "REVERSAL", "VOLATILITY_EXPANSION", "MARGIN_SPIKE")


class StressScenarioError(ValueError):
    """Invalid stress block or transparent perturbation specification."""


@dataclass(frozen=True, slots=True)
class HistoricalStressBlock:
    block_id: str
    source_sha256: str
    returns: tuple[float, ...]
    margin_fractions: tuple[float, ...]
    reversal_start: int


@dataclass(frozen=True, slots=True)
class StressScenario:
    scenario_id: str
    version: str
    kind: str
    historical_block_id: str
    source_sha256: str
    block_sha256: str
    returns: tuple[float, ...]
    margin_fractions: tuple[float, ...]
    perturbation: Mapping[str, float | int | str]
    scenario_sha256: str
    synthetic: bool


@dataclass(frozen=True, slots=True)
class StressScenarioFamily:
    version: str
    scenarios: tuple[StressScenario, ...]
    family_sha256: str
    research_only: bool = True
    promotion_authorized: bool = False


def build_stress_scenario_family(*, blocks: tuple[HistoricalStressBlock, ...],
                                 version: str = "1.0.0",
                                 crash_shock: float = 0.12,
                                 volatility_multiplier: float = 2.0,
                                 margin_multiplier: float = 2.0) -> StressScenarioFamily:
    """Expand historical blocks into original and four deterministic stress kinds."""
    if not isinstance(blocks, tuple) or not blocks:
        raise StressScenarioError("nonempty immutable historical block tuple is required")
    if not isinstance(version, str) or not version.strip():
        raise StressScenarioError("scenario family version is required")
    params = (crash_shock, volatility_multiplier, margin_multiplier)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in params) or not 0 < crash_shock <= 1 or volatility_multiplier <= 1 or margin_multiplier <= 1:
        raise StressScenarioError("crash shock must be in (0,1], expansion multipliers must exceed one")
    ids: set[str] = set()
    scenarios: list[StressScenario] = []
    for block in blocks:
        if not isinstance(block, HistoricalStressBlock) or not isinstance(block.block_id, str) or not block.block_id.strip():
            raise StressScenarioError("typed identified historical blocks are required")
        if block.block_id in ids:
            raise StressScenarioError("historical block IDs must be unique")
        ids.add(block.block_id)
        if not isinstance(block.source_sha256, str) or _SHA256.fullmatch(block.source_sha256) is None:
            raise StressScenarioError("historical block source requires lowercase SHA-256 provenance")
        if (not isinstance(block.returns, tuple) or not block.returns
                or not isinstance(block.margin_fractions, tuple)
                or len(block.returns) != len(block.margin_fractions)):
            raise StressScenarioError("return and margin paths must be aligned nonempty tuples")
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
               or x < -1.0 for x in (*block.returns, *block.margin_fractions)):
            raise StressScenarioError("returns and margins must be finite; simple returns cannot be below -100%")
        if any(x < 0 for x in block.margin_fractions):
            raise StressScenarioError("margin fractions must be nonnegative")
        if type(block.reversal_start) is not int or not 0 <= block.reversal_start < len(block.returns):
            raise StressScenarioError("reversal start must index the historical block")
        block_body = {"block_id": block.block_id, "source_sha256": block.source_sha256,
                      "returns": block.returns, "margin_fractions": block.margin_fractions,
                      "reversal_start": block.reversal_start}
        block_hash = _digest(block_body)
        specs: tuple[tuple[str, dict[str, float | int | str]], ...] = (
            ("HISTORICAL", {"operation": "identity"}),
            ("CRASH", {"operation": "additive_shock_at_reversal_start", "shock_fraction": -float(crash_shock),
                       "index": block.reversal_start, "lower_clip": -1.0}),
            ("REVERSAL", {"operation": "negate_returns_from_index", "index": block.reversal_start}),
            ("VOLATILITY_EXPANSION", {"operation": "multiply_returns", "multiplier": float(volatility_multiplier)}),
            ("MARGIN_SPIKE", {"operation": "multiply_margin_fraction", "multiplier": float(margin_multiplier)}),
        )
        for kind, spec in specs:
            returns = list(block.returns)
            margins = list(block.margin_fractions)
            if kind == "CRASH":
                index = block.reversal_start
                returns[index] = max(-1.0, returns[index] - crash_shock)
            elif kind == "REVERSAL":
                returns[block.reversal_start:] = [-value for value in returns[block.reversal_start:]]
            elif kind == "VOLATILITY_EXPANSION":
                returns = [value * volatility_multiplier for value in returns]
            elif kind == "MARGIN_SPIKE":
                margins = [value * margin_multiplier for value in margins]
            scenario_id = f"{version}:{block.block_id}:{kind}"
            body = {"schema": "fb.learning.stress_scenario.v1", "scenario_id": scenario_id,
                    "version": version, "kind": kind, "historical_block_id": block.block_id,
                    "source_sha256": block.source_sha256, "block_sha256": block_hash,
                    "returns": returns, "margin_fractions": margins, "perturbation": spec,
                    "synthetic": kind != "HISTORICAL"}
            scenarios.append(StressScenario(scenario_id, version, kind, block.block_id,
                block.source_sha256, block_hash, tuple(returns), tuple(margins), spec,
                _digest(body), kind != "HISTORICAL"))
    body = {"schema": "fb.learning.stress_scenario_family.v1", "version": version,
            "scenarios": [scenario.scenario_sha256 for scenario in scenarios]}
    return StressScenarioFamily(version, tuple(scenarios), _digest(body))


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


__all__ = ["HistoricalStressBlock", "SCENARIO_KINDS", "StressScenario",
           "StressScenarioError", "StressScenarioFamily", "build_stress_scenario_family"]
