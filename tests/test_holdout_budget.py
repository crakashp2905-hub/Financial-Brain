from datetime import datetime, timedelta, timezone

import pytest

from financial_brain.research.holdout_budget import (
    HoldoutBudget, HoldoutBudgetError, HoldoutExposureLedger,
)


AT = datetime(2026, 11, 30, tzinfo=timezone.utc)


def _budget(**changes):
    values = {"holdout_id": "holdout-2026q4", "dataset_manifest_sha256": "a" * 64,
              "period_manifest_sha256": "b" * 64, "max_candidate_views": 2,
              "observations_per_view": 50, "max_observations": 100,
              "expires_at": AT + timedelta(days=30)}
    values.update(changes)
    return HoldoutBudget(**values)


def test_predeclared_sealed_budget_records_each_candidate_period_view(tmp_path):
    with HoldoutExposureLedger(tmp_path / "holdouts.sqlite", signing_key=b"s" * 32) as ledger:
        seal = ledger.seal_budget(_budget(), declared_at=AT)
        first = ledger.authorize_view(holdout_id="holdout-2026q4", candidate_sha256="c" * 64,
                                      candidate_source_sha256="d" * 64, observations=50,
                                      decision_at=AT + timedelta(days=1))
        assert len(seal) == len(first) == 64
        report = ledger.exposure_report("holdout-2026q4")
        assert report["candidate_views_used"] == 1
        assert report["candidate_views_remaining"] == 1
        assert report["candidate_views"][0]["candidate_sha256"] == "c" * 64
        assert report["candidate_views"][0]["period_manifest_sha256"] == "b" * 64
        assert ledger.verify_chain()


def test_budget_fails_closed_on_repeated_candidate_and_exhausted_samples(tmp_path):
    with HoldoutExposureLedger(tmp_path / "holdouts.sqlite", signing_key=b"s" * 32) as ledger:
        ledger.seal_budget(_budget(), declared_at=AT)
        kwargs = {"holdout_id": "holdout-2026q4", "candidate_sha256": "c" * 64,
                  "candidate_source_sha256": "d" * 64, "observations": 50,
                  "decision_at": AT + timedelta(days=1)}
        ledger.authorize_view(**kwargs)
        with pytest.raises(HoldoutBudgetError, match="already viewed"):
            ledger.authorize_view(**kwargs)
        ledger.authorize_view(**{**kwargs, "candidate_sha256": "e" * 64})
        with pytest.raises(HoldoutBudgetError, match="exhausted"):
            ledger.authorize_view(**{**kwargs, "candidate_sha256": "f" * 64})


def test_budget_requires_predeclaration_signature_key_and_valid_limits(tmp_path):
    with pytest.raises(HoldoutBudgetError, match="32 bytes"):
        HoldoutExposureLedger(tmp_path / "bad.sqlite", signing_key=b"short")
    with pytest.raises(HoldoutBudgetError, match="cannot cover"):
        _budget(max_candidate_views=3, observations_per_view=50, max_observations=100)
    with HoldoutExposureLedger(tmp_path / "holdouts.sqlite", signing_key=b"s" * 32) as ledger:
        with pytest.raises(HoldoutBudgetError, match="predeclared"):
            ledger.authorize_view(holdout_id="missing", candidate_sha256="c" * 64,
                                  candidate_source_sha256="d" * 64, observations=1, decision_at=AT)
