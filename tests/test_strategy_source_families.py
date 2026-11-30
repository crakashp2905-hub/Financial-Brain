from dataclasses import replace
from pathlib import Path

import pytest

from financial_brain.research.strategy_idea_proposal import (
    AvailabilityClock, AvailabilityStatus, FeatureAvailability, IdeaProposalError,
    validate_idea_proposal,
)
from financial_brain.research.strategy_source_families import (
    StrategySourceFamily, UnknownStrategySourceFamily, assess_source_family_coverage,
    require_diverse_source_families, resolve_source_family, source_family_inventory,
)
from test_strategy_idea_proposal import _proposal
from test_strategy_grammar import _grammar


def _feature(feature_id: str, family: str) -> FeatureAvailability:
    return FeatureAvailability(feature_id, family, "1d", AvailabilityStatus.AVAILABLE,
        AvailabilityClock.BAR_END_TIME, 60.0, 120.0, "a" * 64)


def test_inventory_covers_eight_requested_families_and_existing_code():
    inventory = source_family_inventory()
    assert {row.family for row in inventory} == set(StrategySourceFamily)
    for row in inventory:
        assert row.implementation_refs and row.evidence_limit
        for ref in row.implementation_refs:
            assert Path(ref).is_file(), ref


def test_proposal_family_aliases_are_canonical_and_unknown_sources_fail_closed():
    assert resolve_source_family("cash-equity-eod") is StrategySourceFamily.PRICE_VOLUME
    invalid = replace(_proposal(), feature_availability=(_feature("close", "invented-feed"),))
    with pytest.raises(IdeaProposalError, match="unregistered feature source family"):
        validate_idea_proposal(invalid, _grammar())
    with pytest.raises(UnknownStrategySourceFamily):
        resolve_source_family(" ")


def test_research_batch_gate_requires_all_eight_families():
    family_aliases = [row.aliases[0] for row in source_family_inventory()]
    complete = replace(_proposal(), feature_availability=tuple(
        _feature("close" if i == 0 else f"input-{i}", family)
        for i, family in enumerate(family_aliases)
    ))
    coverage = require_diverse_source_families((complete,))
    assert coverage.diversified
    assert all(count == 1 for _, count in coverage.counts)

    narrow = replace(_proposal(), feature_availability=(_feature("close", "momentum"),))
    incomplete = assess_source_family_coverage((narrow,))
    assert not incomplete.diversified
    assert len(incomplete.missing) == 7
    with pytest.raises(ValueError, match="omits source families"):
        require_diverse_source_families((narrow,))
