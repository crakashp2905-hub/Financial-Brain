"""Evidence-backed source-family taxonomy for strategy research proposals.

The inventory records code presence, not entitlement or data coverage. A family only
counts toward a diversified proposal batch when a proposal declares a known family;
unknown labels fail closed rather than inflating apparent research breadth.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Iterable


class StrategySourceFamily(StrEnum):
    PRICE_VOLUME = "price_volume"
    FILINGS = "filings"
    FUNDAMENTALS = "financial_fundamentals"
    MOMENTUM = "momentum"
    LIQUIDITY = "liquidity"
    OPTIONS_MICROSTRUCTURE = "options_microstructure"
    ETF_PREMIUMS = "etf_premiums"
    CORPORATE_ACTIONS = "corporate_actions"


@dataclass(frozen=True, slots=True)
class SourceFamilyInventory:
    family: StrategySourceFamily
    aliases: tuple[str, ...]
    implementation_refs: tuple[str, ...]
    evidence_limit: str


_INVENTORY = (
    SourceFamilyInventory(StrategySourceFamily.PRICE_VOLUME,
        ("price_volume", "cash-equity-eod", "nse_eq", "price-volume"),
        ("src/financial_brain/features/indicators.py", "src/financial_brain/features/prices.py"),
        "Historical calculations exist; per-row provider availability is not universal."),
    SourceFamilyInventory(StrategySourceFamily.FILINGS,
        ("filings", "exchange-filings", "bse-filings"),
        ("src/financial_brain/ingest/integrated_filing.py", "src/financial_brain/research/retrieval.py"),
        "Filing and publication timestamps exist in paths, but coverage and PIT audits remain source-specific."),
    SourceFamilyInventory(StrategySourceFamily.FUNDAMENTALS,
        ("financial_fundamentals", "fundamentals", "xbrl-fundamentals"),
        ("src/financial_brain/ingest/xbrl_results.py", "src/financial_brain/features/fundamentals_pit.py"),
        "Point-in-time fundamentals exist; field completeness and restatement coverage vary."),
    SourceFamilyInventory(StrategySourceFamily.MOMENTUM,
        ("momentum", "price-momentum"),
        ("src/financial_brain/features/indicators.py", "src/financial_brain/features/technical.py"),
        "Momentum is computed from price history, so it is a distinct signal family, not an independent raw feed."),
    SourceFamilyInventory(StrategySourceFamily.LIQUIDITY,
        ("liquidity", "quote-liquidity", "cash-liquidity"),
        ("src/financial_brain/features/etf_liquidity.py", "src/financial_brain/ingest/quote_archive.py"),
        "Volume proxies are broad; observed quote/depth and receipt-time coverage vary."),
    SourceFamilyInventory(StrategySourceFamily.OPTIONS_MICROSTRUCTURE,
        ("options_microstructure", "options-quotes", "option-depth"),
        ("src/financial_brain/ingest/options_quotes.py", "src/financial_brain/forward_edge/option_depth_curve.py"),
        "Options analytics and quote ingestion exist; historical contract/depth coverage is not complete."),
    SourceFamilyInventory(StrategySourceFamily.ETF_PREMIUMS,
        ("etf_premiums", "etf-premium", "etf-pricing"),
        ("src/financial_brain/features/etf_pricing.py", "src/financial_brain/features/etf_valuation.py"),
        "ETF pricing/valuation features exist; synchronized NAV and market quote history is not guaranteed."),
    SourceFamilyInventory(StrategySourceFamily.CORPORATE_ACTIONS,
        ("corporate_actions", "corp-actions", "corporate-actions"),
        ("src/financial_brain/ingest/corpact_feed.py", "src/financial_brain/features/event_availability.py"),
        "Corporate-action ingestion exists; historical as-known reconstruction must be verified per event."),
)

_BY_ALIAS = {alias: row for row in _INVENTORY for alias in row.aliases}


class UnknownStrategySourceFamily(ValueError):
    """A proposal used an unregistered source label."""


def resolve_source_family(value: str) -> StrategySourceFamily:
    """Map a declared source label to one canonical research family."""
    if not isinstance(value, str) or not value.strip():
        raise UnknownStrategySourceFamily("strategy source family is required")
    row = _BY_ALIAS.get(value.strip().casefold())
    if row is None:
        raise UnknownStrategySourceFamily(f"unregistered strategy source family: {value!r}")
    return row.family


@dataclass(frozen=True, slots=True)
class SourceFamilyCoverage:
    counts: tuple[tuple[StrategySourceFamily, int], ...]
    missing: tuple[StrategySourceFamily, ...]

    @property
    def diversified(self) -> bool:
        return not self.missing


def assess_source_family_coverage(proposals: Iterable[object]) -> SourceFamilyCoverage:
    """Require all eight source families to be represented across a research batch.

    Inputs are proposal-like objects with ``feature_availability`` rows, avoiding a
    dependency cycle with the proposal contract.
    """
    counts: Counter[StrategySourceFamily] = Counter()
    for proposal in proposals:
        features = getattr(proposal, "feature_availability", None)
        if not isinstance(features, tuple):
            raise TypeError("research batch entries must declare a tuple of feature availability")
        for feature in features:
            source_family = getattr(feature, "source_family", None)
            if not isinstance(source_family, str):
                raise TypeError("feature availability source_family must be text")
            counts[resolve_source_family(source_family)] += 1
    missing = tuple(family for family in StrategySourceFamily if not counts[family])
    return SourceFamilyCoverage(tuple((family, counts[family]) for family in StrategySourceFamily), missing)


def require_diverse_source_families(proposals: Iterable[object]) -> SourceFamilyCoverage:
    """Fail closed unless a batch spans every registered source family."""
    coverage = assess_source_family_coverage(proposals)
    if not coverage.diversified:
        names = ", ".join(family.value for family in coverage.missing)
        raise ValueError(f"strategy research batch omits source families: {names}")
    return coverage


def source_family_inventory() -> tuple[SourceFamilyInventory, ...]:
    """Return deterministic implementation references and explicit evidence limits."""
    return _INVENTORY


__all__ = ["SourceFamilyCoverage", "SourceFamilyInventory", "StrategySourceFamily",
           "UnknownStrategySourceFamily", "assess_source_family_coverage",
           "require_diverse_source_families", "resolve_source_family", "source_family_inventory"]
