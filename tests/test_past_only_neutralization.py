from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from financial_brain.features.neutralization import (
    NeutralizationError,
    NeutralizationObservation,
    fit_past_only_neutralizer,
)


DECISION = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


def observations(*, sessions=8, names=30, offset_days=1, seed=19, constant_corporate_action=False):
    rng = np.random.default_rng(seed)
    rows = []
    for session in range(sessions):
        as_of = DECISION - timedelta(days=offset_days + sessions - session)
        for asset in range(names):
            sector = f"S{asset % 5}"
            size, liquidity, beta = rng.normal(size=3)
            corporate_action = (0.0 if constant_corporate_action
                                else float((asset + session) % 3 == 0))
            noise = rng.normal(scale=.2)
            signal = (0.4 * size - 0.25 * liquidity + 0.5 * beta
                      + .15 * corporate_action + .3 * int(sector == "S4") + noise)
            rows.append(NeutralizationObservation(
                f"A{asset:03d}", as_of, as_of - timedelta(seconds=1), signal, sector,
                size, liquidity, beta, corporate_action))
    return rows


def test_neutralizer_fits_only_historical_exposures_then_residualizes_current_cross_section():
    train = observations()
    model = fit_past_only_neutralizer(train, decision_at=DECISION)
    current_rows = observations(sessions=1, names=200, offset_days=0, seed=79)
    # Re-anchor the new sample to the actual decision time.
    current_rows = [NeutralizationObservation(
        row.asset_id, DECISION, DECISION - timedelta(seconds=1), row.signal, row.sector,
        row.size, row.liquidity, row.beta, row.corporate_action) for row in current_rows]
    result = model.transform(current_rows)
    residuals = np.asarray([row["neutralized_signal"] for row in result["observations"]])
    exposures = np.asarray([[row.size, row.liquidity, row.beta, row.corporate_action]
                            for row in current_rows])
    assert result["status"] == "COMPLETE"
    assert set(result["active_controls"]) == {"size", "liquidity", "beta", "corporate_action"}
    assert result["training_sessions"] == 8
    assert result["training_end"] < result["decision_at"]
    assert len(result["training_panel_sha256"]) == 64
    assert max(abs(np.corrcoef(residuals, exposures[:, index])[0, 1])
               for index in range(exposures.shape[1])) < .3


def test_fit_rejects_current_or_future_data_and_requires_available_past_samples():
    train = observations()
    current = NeutralizationObservation("future", DECISION, DECISION,
                                        0, "S0", 1, 1, 1, 0)
    with pytest.raises(NeutralizationError, match="strictly earlier"):
        fit_past_only_neutralizer([*train, current], decision_at=DECISION)
    with pytest.raises(NeutralizationError, match="available by"):
        NeutralizationObservation("late", DECISION - timedelta(days=1), DECISION,
                                  0, "S0", 1, 1, 1, 0)
    with pytest.raises(NeutralizationError, match="too few distinct sessions"):
        fit_past_only_neutralizer(observations(sessions=2), decision_at=DECISION,
                                  minimum_rows=20, minimum_sessions=3)


def test_constant_control_is_reported_unsupported_instead_of_claimed_neutralized():
    model = fit_past_only_neutralizer(observations(constant_corporate_action=True),
                                      decision_at=DECISION)
    current = observations(sessions=1, offset_days=0, seed=23, constant_corporate_action=True)
    current = [NeutralizationObservation(row.asset_id, DECISION, DECISION - timedelta(seconds=1),
                                         row.signal, row.sector, row.size, row.liquidity, row.beta,
                                         row.corporate_action) for row in current]
    result = model.transform(current)
    assert result["status"] == "DEGRADED"
    assert "corporate_action" in result["unsupported_controls"]
    assert "corporate_action" not in result["active_controls"]


def test_transform_refuses_unseen_sector_and_duplicate_current_asset():
    model = fit_past_only_neutralizer(observations(), decision_at=DECISION)
    current = observations(sessions=1, offset_days=0, seed=29)
    current = [NeutralizationObservation(row.asset_id, DECISION, DECISION - timedelta(seconds=1),
                                         row.signal, row.sector, row.size, row.liquidity, row.beta,
                                         row.corporate_action) for row in current]
    unseen = NeutralizationObservation("unknown", DECISION, DECISION - timedelta(seconds=1),
                                       1, "NEW", 1, 2, .9, 0)
    with pytest.raises(NeutralizationError, match="sectors absent"):
        model.transform([*current, unseen])
    with pytest.raises(NeutralizationError, match="unique"):
        model.transform([current[0], current[0]])

