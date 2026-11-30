"""Explicit structural and search budgets for typed strategy research candidates."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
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
    max_candidates_per_family: int | None = None

    def __post_init__(self) -> None:
        for name in ("max_population_size", "max_generation_size", "max_mutations_per_parent",
                     "max_total_evaluations"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 1_000_000:
                raise StrategyBudgetError(f"{name} must be an integer in [1, 1000000]")
        family_limit = self.max_candidates_per_family
        if family_limit is None:
            object.__setattr__(self, "max_candidates_per_family", self.max_total_evaluations)
        elif type(family_limit) is not int or not 1 <= family_limit <= self.max_total_evaluations:
            raise StrategyBudgetError("max_candidates_per_family must be in [1, max_total_evaluations]")
        turnover = self.maximum_portfolio_turnover_fraction_per_session
        if (isinstance(turnover, bool) or not isinstance(turnover, (int, float))
                or not math.isfinite(turnover) or turnover <= 0):
            raise StrategyBudgetError("portfolio turnover limit must be explicitly finite and positive")

    def body(self) -> dict[str, int | float]:
        assert self.max_candidates_per_family is not None
        return {
            "max_population_size": self.max_population_size,
            "max_generation_size": self.max_generation_size,
            "max_mutations_per_parent": self.max_mutations_per_parent,
            "max_total_evaluations": self.max_total_evaluations,
            "maximum_portfolio_turnover_fraction_per_session":
                self.maximum_portfolio_turnover_fraction_per_session,
            "max_candidates_per_family": self.max_candidates_per_family,
        }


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
            "schema": "fb.strategy_candidate_budget_receipt.v2",
            "semantic_trial_sha256": self.semantic_trial_sha256,
            "complexity": {
                "transform_count": self.complexity.transform_count,
                "logic_depth": self.complexity.logic_depth,
                "total_lookback_work": self.complexity.total_lookback_work,
                "parameter_count": self.complexity.parameter_count,
                "hypothesis_count": self.complexity.hypothesis_count,
                "serialized_bytes": self.complexity.serialized_bytes,
            },
            "search_limits": self.search_limits.body(),
            "generation_size": self.generation_size,
            "population_size": self.population_size,
            "mutations_for_parent": self.mutations_for_parent,
            "candidate_evaluation_charge": candidate_evaluation_charge(
                self.generation_size, self.population_size, self.mutations_for_parent,
            ),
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
    evaluation_charge = candidate_evaluation_charge(generation_size, population_size, mutations_for_parent)
    if evaluations_to_date + evaluation_charge > search_limits.max_total_evaluations:
        raise StrategyBudgetError("candidate generation exceeds the remaining total evaluation budget")
    family_limit = search_limits.max_candidates_per_family
    assert family_limit is not None
    if evaluations_to_date + evaluation_charge > family_limit:
        raise StrategyBudgetError("candidate generation exceeds the remaining family candidate budget")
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


def candidate_evaluation_charge(generation_size: int, population_size: int, mutations_for_parent: int) -> int:
    """Count generated proposals plus each configured parent mutation as budget consumption."""
    return generation_size + population_size * mutations_for_parent


def strategy_family_sha256(grammar: StrategyGrammar) -> str:
    """Derive a stable research-family key from economic mechanism, horizon and scope."""
    if not isinstance(grammar, StrategyGrammar):
        raise StrategyBudgetError("family identity requires a typed StrategyGrammar")
    hypothesis = next((row for row in grammar.economic_hypotheses
                       if row.hypothesis_id == grammar.candidate_hypothesis_id), None)
    if hypothesis is None:
        raise StrategyBudgetError("family identity requires the primary economic hypothesis")
    body = {
        "schema": "fb.strategy_research_family.v1",
        "economic_category": hypothesis.category.value,
        "mechanism": " ".join(hypothesis.mechanism_statement.casefold().split()),
        "predicted_direction": hypothesis.predicted_direction.value,
        "failure_regime": " ".join(hypothesis.failure_regime.casefold().split()),
        "horizon_bars": grammar.forecast_horizon_bars,
        "venues": sorted(grammar.instrument_scope.venues),
        "asset_classes": sorted(value.value for value in grammar.instrument_scope.asset_classes),
        "instrument_ids": sorted(grammar.instrument_scope.instrument_ids),
    }
    return _strategy_family_digest(body)


def strategy_family_sha256_from_body(grammar_body: object) -> str:
    """Derive family identity from the canonical AST stored in historical manifests."""
    if not isinstance(grammar_body, dict):
        raise StrategyBudgetError("stored family identity requires a grammar object")
    scope = grammar_body.get("instrument_scope")
    hypotheses = grammar_body.get("economic_hypotheses")
    candidate_id = grammar_body.get("candidate_hypothesis_id")
    if not isinstance(scope, dict) or not isinstance(hypotheses, list) or not isinstance(candidate_id, str):
        raise StrategyBudgetError("stored grammar is missing family identity fields")
    hypothesis = next((row for row in hypotheses
                       if isinstance(row, dict) and row.get("hypothesis_id") == candidate_id), None)
    if not isinstance(hypothesis, dict):
        raise StrategyBudgetError("stored grammar has no primary economic hypothesis")
    mechanism = hypothesis.get("mechanism_statement")
    category = hypothesis.get("category")
    direction = hypothesis.get("predicted_direction")
    failure_regime = hypothesis.get("failure_regime")
    horizon = grammar_body.get("forecast_horizon_bars")
    venues = scope.get("venues")
    classes = scope.get("asset_classes")
    instruments = scope.get("instrument_ids")
    if (not all(isinstance(value, str) and value.strip()
                for value in (mechanism, category, direction, failure_regime))
            or type(horizon) is not int
            or not isinstance(venues, list) or not isinstance(classes, list)
            or not isinstance(instruments, list)):
        raise StrategyBudgetError("stored grammar contains invalid family identity values")
    if any(not isinstance(value, str) for value in (*venues, *classes, *instruments)):
        raise StrategyBudgetError("stored grammar scope values must be strings")
    assert isinstance(mechanism, str)
    assert isinstance(category, str)
    assert isinstance(direction, str)
    assert isinstance(failure_regime, str)
    return _strategy_family_digest({
        "schema": "fb.strategy_research_family.v1",
        "economic_category": category,
        "mechanism": " ".join(mechanism.casefold().split()),
        "predicted_direction": direction,
        "failure_regime": " ".join(failure_regime.casefold().split()),
        "horizon_bars": horizon,
        "venues": sorted(venues),
        "asset_classes": sorted(classes),
        "instrument_ids": sorted(instruments),
    })


def _strategy_family_digest(body: Mapping[str, object]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


__all__ = [
    "CandidateBudgetReceipt", "CandidateComplexity", "SearchLimits", "StrategyBudgetError",
    "StructuralLimits", "admit_search_candidate", "enforce_structural_limits",
    "candidate_evaluation_charge", "measure_candidate_complexity", "strategy_family_sha256",
    "strategy_family_sha256_from_body",
]
