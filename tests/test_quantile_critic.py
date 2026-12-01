from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from financial_brain.learning.quantile_critic import (
    LinearQuantileCritic,
    QuantileCriticError,
    QuantileTrainingRow,
    fit_linear_quantile_critic,
    fit_chronological_quantile_critic,
    quantile_training_rows_from_risk_report,
)


def _rows():
    return tuple(QuantileTrainingRow((float(x),), 0.02 * x + noise)
                 for x, noise in ((-1, -0.003), (-1, 0.0), (-1, 0.003),
                                  (1, -0.003), (1, 0.0), (1, 0.003)))


def test_linear_quantile_critic_is_deterministic_and_returns_ordered_bounded_values():
    kwargs = dict(rows=_rows(), quantile_levels=(0.1, 0.5, 0.9), learning_rate=0.01,
                  steps=300, huber_kappa=0.01, bounds=(-0.025, 0.025))
    first = fit_linear_quantile_critic(**kwargs)
    second = fit_linear_quantile_critic(**kwargs)
    assert first == second
    predicted = first.predict((0.5,))
    assert tuple(sorted(predicted)) == predicted
    assert all(-0.025 <= value <= 0.025 for value in predicted)
    assert first.final_loss >= 0 and first.research_only and not first.promotion_authorized


def test_predictions_clip_to_frozen_financial_bounds():
    critic = fit_linear_quantile_critic(
        (QuantileTrainingRow((1.0,), 0.015), QuantileTrainingRow((2.0,), 0.019)),
        quantile_levels=(0.5,), learning_rate=0.001, steps=200,
        bounds=(-0.02, 0.02), huber_kappa=0.01,
    )
    assert critic.predict((1_000.0,)) == (0.02,)


@pytest.mark.parametrize("kwargs", [
    {"rows": (QuantileTrainingRow((1.0,), 0.0),)},
    {"quantile_levels": (0.5, 0.5)},
    {"steps": 0},
    {"bounds": (1.0, -1.0)},
])
def test_invalid_critic_inputs_fail_closed(kwargs):
    values = dict(rows=_rows(), quantile_levels=(0.5,), steps=10, bounds=(-0.1, 0.1))
    values.update(kwargs)
    with pytest.raises(QuantileCriticError):
        fit_linear_quantile_critic(**values)


def test_feature_width_nonfinite_and_target_bound_mismatches_are_rejected():
    model = fit_linear_quantile_critic(_rows(), quantile_levels=(0.5,), steps=5)
    with pytest.raises(QuantileCriticError, match="width"):
        model.predict((1.0, 2.0))
    with pytest.raises(QuantileCriticError, match="finite"):
        model.predict((float("nan"),))
    with pytest.raises(QuantileCriticError, match="bounds"):
        fit_linear_quantile_critic((QuantileTrainingRow((1.0,), 2.0),
                                    QuantileTrainingRow((2.0,), 3.0)), bounds=(-1.0, 1.0))


def _risk_report(session_count: int = 45) -> dict[str, object]:
    evidence = []
    for index in range(session_count):
        session = date(2026, 1, 1) + timedelta(days=index)
        available_at = (datetime.combine(session, datetime.min.time(), timezone.utc)
                        + timedelta(hours=16)).isoformat()
        evidence.append({
            "session": session.isoformat(),
            "net_return": ((index % 7) - 3) * .001,
            "opening_equity": 100_000.0,
            "cash_weight": .4,
            "benchmark_return": ((index % 5) - 2) * .002,
            "cash_return": .0001,
            "source_ids": {"paper_session_report": f"paper-{index}",
                           "benchmark_return": f"benchmark-{index}",
                           "cash_return": f"cash-{index}"},
            "source_sha256": {"paper_session_report": f"{index + 1:064x}",
                              "benchmark_return": f"{index + 101:064x}",
                              "cash_return": f"{index + 201:064x}"},
            "source_available_at_utc": {
                "paper_session_report": available_at,
                "benchmark_return": available_at,
                "cash_return": available_at,
            },
            "cash_weight_basis": "fixture",
        })
    report = {"schema": "fb.long_horizon_portfolio_risk.v1",
              "sessions": len(evidence), "input_evidence": evidence}
    report["report_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()).hexdigest()
    return report


def test_risk_report_becomes_lagged_critic_rows_and_chronological_holdout():
    rows = quantile_training_rows_from_risk_report(_risk_report(), lookback_sessions=3)
    assert len(rows) == 42
    assert all(len(row.features) == 12 for row in rows)
    assert all(row.feature_available_at_utc < row.target_available_at_utc for row in rows)
    split = rows[32].session_date
    assert split is not None

    critic, validation = fit_chronological_quantile_critic(
        rows, validation_start=split, minimum_validation_rows=5,
        quantile_levels=(.1, .5, .9), steps=100, bounds=(-.1, .1),
    )
    assert validation["training_rows"] == 32
    assert validation["validation_rows"] == 10
    assert validation["evidence_status"] == "SUFFICIENT"
    assert validation["promotion_authorized"] is False
    assert len(validation["validation_dataset_sha256"]) == 64
    assert critic.predict(rows[-1].features) == LinearQuantileCritic.load_checkpoint(
        critic.checkpoint()).predict(rows[-1].features)

    envelope = json.loads(critic.checkpoint())
    envelope["payload"]["coefficients"][0][0] += .01
    with pytest.raises(QuantileCriticError, match="hash mismatch"):
        LinearQuantileCritic.load_checkpoint(json.dumps(envelope).encode())


def test_chronological_critic_refuses_feature_label_time_leakage_and_tampered_report():
    rows = quantile_training_rows_from_risk_report(_risk_report(12), lookback_sessions=2)
    leaking = (replace(rows[0], feature_available_at_utc=rows[0].target_available_at_utc), *rows[1:])
    assert leaking[0].session_date is not None
    with pytest.raises(QuantileCriticError, match="before their target label"):
        fit_chronological_quantile_critic(
            leaking, validation_start=leaking[5].session_date or date.max, minimum_validation_rows=1,
            steps=5, bounds=(-.1, .1),
        )
    report = _risk_report(12)
    report["input_evidence"][0]["net_return"] = 999
    with pytest.raises(QuantileCriticError, match="digest"):
        quantile_training_rows_from_risk_report(report, lookback_sessions=2)
