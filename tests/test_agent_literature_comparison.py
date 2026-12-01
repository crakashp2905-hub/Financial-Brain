from datetime import date, datetime, timezone

import pytest

from financial_brain.agents.literature_comparison import (
    ClaimRelation,
    LiteratureCitation,
    LiteratureComparisonError,
    PublicSource,
    RightsStatus,
    build_literature_comparison,
)


SHA = "a" * 64


def source(**updates):
    values = dict(
        source_id="paper-1", title="Market microstructure study", canonical_url="https://example.org/paper",
        publisher="Example Journal", publication_date=date(2024, 1, 1),
        captured_at_utc=datetime(2026, 12, 1, tzinfo=timezone.utc), content_sha256=SHA,
        rights_status=RightsStatus.OPEN_ACCESS, license_url="https://example.org/license/cc-by",
        attribution_required=True, storage_permitted=True,
    )
    values.update(updates)
    return PublicSource(**values)


def citation(**updates):
    values = dict(source_id="paper-1", locator="section 3, table 2", excerpt_sha256="b" * 64,
                  related_hypothesis_id="hypothesis-1", relation=ClaimRelation.QUALIFIES,
                  rationale="Different market, sample period, and execution assumptions.")
    values.update(updates)
    return LiteratureCitation(**values)


def test_report_is_cited_rights_aware_and_never_alpha_or_trade_evidence():
    report = build_literature_comparison(hypothesis_id="hypothesis-1", hypothesis_sha256=SHA,
                                         sources=(source(),), citations=(citation(),))
    assert report["evidence_tier"] == "LITERATURE_CONTEXT_ONLY"
    assert report["relation_counts"]["QUALIFIES"] == 1
    assert report["sources"][0]["rights_status"] == "OPEN_ACCESS"
    assert report["conclusions"] == {
        "popularity_used_as_evidence": False, "text_similarity_used_as_evidence": False,
        "empirical_alpha_evidence_added": False, "causal_claim_established": False,
        "trading_authorized": False,
    }
    assert len(report["report_sha256"]) == 64


def test_unknown_and_link_only_rights_cannot_authorize_storage():
    with pytest.raises(LiteratureComparisonError, match="cannot permit"):
        source(rights_status=RightsStatus.UNKNOWN, license_url=None, storage_permitted=True)
    link = source(rights_status=RightsStatus.LINK_ONLY, license_url=None, storage_permitted=False)
    assert link.storage_permitted is False


def test_missing_license_for_research_rights_and_unlicensed_storage_fail_closed():
    with pytest.raises(LiteratureComparisonError, match="license_url"):
        source(license_url=None)
    with pytest.raises(LiteratureComparisonError, match="must permit"):
        source(storage_permitted=False)


def test_citations_must_bind_to_registered_source_and_exact_hypothesis():
    with pytest.raises(LiteratureComparisonError, match="unregistered source"):
        build_literature_comparison(hypothesis_id="hypothesis-1", hypothesis_sha256=SHA,
                                    sources=(source(),), citations=(citation(source_id="missing"),))
    with pytest.raises(LiteratureComparisonError, match="different hypothesis"):
        build_literature_comparison(hypothesis_id="hypothesis-1", hypothesis_sha256=SHA,
                                    sources=(source(),), citations=(citation(related_hypothesis_id="other"),))


def test_future_publication_and_naive_capture_time_are_rejected():
    with pytest.raises(LiteratureComparisonError, match="cannot follow"):
        source(publication_date=date(2027, 1, 1))
    with pytest.raises(LiteratureComparisonError, match="timezone-aware"):
        source(captured_at_utc=datetime(2026, 12, 1))


def test_urls_cannot_embed_credentials_and_empty_comparison_is_rejected():
    with pytest.raises(LiteratureComparisonError, match="canonical_url"):
        source(canonical_url="https://user:password@example.org/paper")
    with pytest.raises(LiteratureComparisonError, match="license_url"):
        source(license_url="http://example.org/license")
    with pytest.raises(LiteratureComparisonError, match="at least one"):
        build_literature_comparison(hypothesis_id="hypothesis-1", hypothesis_sha256=SHA,
                                    sources=(), citations=())


def test_source_and_citation_limits_are_bounded():
    sources = tuple(source(source_id=f"s-{i}") for i in range(11))
    with pytest.raises(LiteratureComparisonError, match="bound exceeded"):
        build_literature_comparison(hypothesis_id="hypothesis-1", hypothesis_sha256=SHA,
                                    sources=sources, citations=())
