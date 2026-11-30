"""Explicit structural and search budgets for typed strategy research candidates."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from financial_brain.research.strategy_grammar import StrategyGrammar, StrategyGrammarError
from financial_brain.research.strategy_identity import semantic_strategy_json, semantic_strategy_sha256


class StrategyBudgetError(StrategyGrammarError):
    """Candidate structure, search growth or portfolio turnover exceeds its budget."""


@dataclass(frozen=True, slots=True)
class StructuralLimits:
    max_transform_count: int = 64
    max_logic_depth: int = 16
    max_total_lookback_work: int = 16_384
    max_parameter_count: int = 128
    max_hypothesis_count: int = 32
    max_serialized_bytes: int = 65_536

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise StrategyBudgetError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class SearchLimits:
    max_population_size: int
    max_generation_size: int
    max_mutations_per_parent: int
    max_total_evaluations: int
    maximum_portfolio_turnover_fraction_per_session: float

    def __post_init__(self) -> None:
        for name in ("max_population_size", "max_generation_size", "max_mutations_per_parent",
                     "max_total_evaluations"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise StrategyBudgetError(f"{name} must be a positive integer")
        turnover = self.maximum_portfolio_turnover_fraction_per_session
        if (isinstance(turnover, bool) or not isinstance(turnover, (int, float))
                or not math.isfinite(turnover) or turnover <= 0):
            raise StrategyBudgetError("portfolio turnover limit must be explicitly finite and positive")


@dataclass(frozen=True, slots=True)
class CandidateComplexity:
    transform_count: int
    logic_depth: int
    total_lookback_work: int
    parameter_count: int
    hypothesis_count: int
    serialized_bytes: int


@dataclass(frozen=True, slots=True)
class CandidateBudgetReceipt:
    semantic_trial_sha256: str
    complexity: CandidateComplexity
    planned_portfolio_turnover_fraction: float
    generation_size: int
    population_size: int
    mutations_for_parent: int
    evaluations_to_date: int
    search_limits: SearchLimits
    receipt_sha256: str

    def body(self) -> dict[str, object]:
        return {
            "schema": "fb.strategy_candidate_budget_receipt.v1",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "complexity": {
                "transform_count": self.complexity.transform_count,
                "logic_depth": self.complexity.logic_depth,
                "total_lookback_work": self.complexity.total_lookback_work,
                "parameter_count": self.complexity.parameter_count,
                "hypothesis_count": self.complexity.hypothesis_count,
                "serialized_bytes": self.complexity.serialized_bytes,
            },
            "search_limits": {
                "max_population_size": self.search_limits.max_population_size,
                "max_generation_size": self.search_limits.max_generation_size,
                "max_mutations_per_parent": self.search_limits.max_mutations_per_parent,
                "max_total_evaluations": self.search_limits.max_total_evaluations,
                "maximum_portfolio_turnover_fraction_per_session":
                    self.search_limits.maximum_portfolio_turnover_fraction_per_session,
            },
            "generation_size": self.generation_size,
            "population_size": self.population_size,
            "mutations_for_parent": self.mutations_for_parent,
            "evaluations_to_date": self.evaluations_to_date,
            "planned_portfolio_turnover_fraction": self.planned_portfolio_turnover_fraction,
        }


def measure_candidate_complexity(grammar: StrategyGrammar) -> CandidateComplexity:
    if not isinstance(grammar, StrategyGrammar):
        raise StrategyBudgetError("complexity measurement requires a typed StrategyGrammar")
    by_output = {row.output_id: row for row in grammar.feature_transforms}
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def depth(output_id: str) -> int:
        if output_id in memo:
            return memo[output_id]
        if output_id in visiting:
            raise StrategyBudgetError("candidate transform graph contains a cycle")
        visiting.add(output_id)
        row = by_output[output_id]
        value = 1 + (depth(row.source_feature) if row.source_feature in by_output else 0)
        visiting.remove(output_id)
        memo[output_id] = value
        return value

    try:
        logic_depth = max((depth(output) for output in by_output), default=0)
        lookback_work = sum(max(1, row.lookback_bars) for row in grammar.feature_transforms)
        parameter_count = sum(len(row.parameters) for row in grammar.feature_transforms)
        parameter_count += sum(3 for _ in (grammar.event_trigger, grammar.entry.trigger, grammar.exit.trigger))
        serialized = semantic_strategy_json(grammar).encode("utf-8")
    except RecursionError as exc:
        raise StrategyBudgetError("candidate grammar is cyclic or too deep to measure safely") from exc
    return CandidateComplexity(
        len(grammar.feature_transforms), logic_depth, lookback_work, parameter_count,
        len(grammar.economic_hypotheses), len(serialized),
    )


def enforce_structural_limits(
    grammar: StrategyGrammar, limits: StructuralLimits = StructuralLimits(),
) -> CandidateComplexity:
    complexity = measure_candidate_complexity(grammar)
    checks = (
        (complexity.transform_count <= limits.max_transform_count, "transform count"),
        (complexity.logic_depth <= limits.max_logic_depth, "logic depth"),
        (complexity.total_lookback_work <= limits.max_total_lookback_work, "total lookback work"),
        (complexity.parameter_count <= limits.max_parameter_count, "parameter count"),
        (complexity.hypothesis_count <= limits.max_hypothesis_count, "hypothesis count"),
        (complexity.serialized_bytes <= limits.max_serialized_bytes, "serialized grammar size"),
    )
    for accepted, label in checks:
        if not accepted:
            raise StrategyBudgetError(f"candidate exceeds {label} limit")
    return complexity


def admit_search_candidate(
    grammar: StrategyGrammar,
    search_limits: SearchLimits,
    *,
    generation_size: int,
    population_size: int,
    mutations_for_parent: int,
    evaluations_to_date: int,
    planned_portfolio_turnover_fraction: float,
    structural_limits: StructuralLimits = StructuralLimits(),
) -> CandidateBudgetReceipt:
    """Fail closed on candidate complexity, genetic expansion, trial count or turnover."""
    if not isinstance(search_limits, SearchLimits):
        raise StrategyBudgetError("search admission requires explicit search and turnover limits")
    for name, value in (("generation_size", generation_size), ("population_size", population_size),
                        ("mutations_for_parent", mutations_for_parent),
                        ("evaluations_to_date", evaluations_to_date)):
        if type(value) is not int or value < 0:
            raise StrategyBudgetError(f"{name} must be a non-negative integer")
    if generation_size == 0 or generation_size > search_limits.max_generation_size:
        raise StrategyBudgetError("generation exceeds configured candidate cap")
    if population_size == 0 or population_size > search_limits.max_population_size:
        raise StrategyBudgetError("population exceeds configured candidate cap")
    if mutations_for_parent > search_limits.max_mutations_per_parent:
        raise StrategyBudgetError("parent mutation count exceeds configured cap")
    if evaluations_to_date >= search_limits.max_total_evaluations:
        raise StrategyBudgetError("search has exhausted its total evaluation budget")
    if (isinstance(planned_portfolio_turnover_fraction, bool)
            or not isinstance(planned_portfolio_turnover_fraction, (int, float))
            or not math.isfinite(planned_portfolio_turnover_fraction)
            or planned_portfolio_turnover_fraction < 0):
        raise StrategyBudgetError("planned portfolio turnover must be finite and non-negative")
    if planned_portfolio_turnover_fraction > search_limits.maximum_portfolio_turnover_fraction_per_session:
        raise StrategyBudgetError("candidate exceeds the configured portfolio turnover budget")

    complexity = enforce_structural_limits(grammar, structural_limits)
    provisional = CandidateBudgetReceipt(
        semantic_strategy_sha256(grammar), complexity, float(planned_portfolio_turnover_fraction), generation_size,
        population_size, mutations_for_parent, evaluations_to_date, search_limits, "",
    )
    body = provisional.body()
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
    return CandidateBudgetReceipt(semantic_strategy_sha256(grammar), complexity,
                                  float(planned_portfolio_turnover_fraction), generation_size,
                                  population_size, mutations_for_parent, evaluations_to_date,
                                  search_limits, digest)


__all__ = [
    "CandidateBudgetReceipt", "CandidateComplexity", "SearchLimits", "StrategyBudgetError",
    "StructuralLimits", "admit_search_candidate", "enforce_structural_limits",
    "measure_candidate_complexity",
]
