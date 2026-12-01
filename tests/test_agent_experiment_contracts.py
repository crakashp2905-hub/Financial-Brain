from dataclasses import replace
from datetime import datetime, timezone

import pytest

from financial_brain.agents.experiment_contracts import (
    DataContract,
    ExperimentContractBundle,
    ExperimentContractError,
    ProtocolContract,
    RewardContract,
)
from financial_brain.learning.lifecycle import TrialIdentity

NOW = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)
H = "a" * 64


def data_contract(**changes):
    values = {
        "dataset_id": "kite-nse-minute-bars",
        "dataset_version": "2026-11-29-v1",
        "dataset_sha256": H,
        "market": "NSE",
        "universe": ("NSE:INFY", "NSE:RELIANCE"),
        "bar_interval": "1m",
        "feature_ids": ("atr_14", "returns_1m", "volume_zscore"),
        "feature_schema_sha256": "b" * 64,
        "source_rights_sha256": "c" * 64,
        "data_cutoff_utc": NOW,
    }
    values.update(changes)
    return DataContract(**values)


def reward_contract(**changes):
    values = {"reward_id": "after-cost-net-excess", "version": "v1",
              "definition": "net excess return after fees, slippage, and taxes",
              "primary_metric": "net_excess_return", "horizon": "intraday_15m",
              "includes_costs": True}
    values.update(changes)
    return RewardContract(**values)


def protocol_contract(**changes):
    values = {"protocol_id": "purged-walk-forward", "version": "v1", "method": "WALK_FORWARD",
              "primary_metric": "net_excess_return", "minimum_observations": 100,
              "train_window_sessions": 252, "test_window_sessions": 21, "embargo_sessions": 5,
              "multiple_testing_family": "intraday-momentum-family-v1",
              "cost_model_sha256": "d" * 64, "code_sha256": "e" * 64}
    values.update(changes)
    return ProtocolContract(**values)


def test_data_reward_and_protocol_contracts_have_versioned_content_hashes():
    data = data_contract()
    reward = reward_contract()
    protocol = protocol_contract()
    assert data.body()["schema_id"] == "fb.data-contract.v1"
    assert reward.body()["schema_id"] == "fb.reward-contract.v1"
    assert protocol.body()["schema_id"] == "fb.experiment-protocol.v1"
    for digest in (data.sha256, reward.sha256, protocol.sha256):
        assert len(digest) == 64
    assert data.sha256 != replace(data, dataset_version="2026-11-29-v2").sha256
    assert reward.sha256 != replace(reward, definition="gross return").sha256
    assert protocol.sha256 != replace(protocol, embargo_sessions=10).sha256


def test_contract_bundle_is_content_addressed_and_can_be_pinned_to_trial_identity():
    bundle = ExperimentContractBundle(data_contract(), reward_contract(), protocol_contract())
    changed = replace(bundle, protocol=replace(bundle.protocol, test_window_sessions=42))
    assert bundle.sha256 != changed.sha256
    identity = TrialIdentity(
        trial_id="trial-1", hypothesis_sha256="f" * 64, family="intraday_momentum",
        universe=("NSE:INFY", "NSE:RELIANCE"), horizon="intraday_15m",
        dataset_version="2026-11-29-v1", dataset_sha256=H,
        feature_set=("atr_14", "returns_1m", "volume_zscore"),
        feature_schema_sha256="b" * 64, contract_bundle_sha256=bundle.sha256,
        action_space=("BUY", "NO_TRADE"), reward_definition_sha256="c" * 64,
        risk_coefficients_sha256="9" * 64,
        code_sha256="d" * 64, cost_model_sha256="e" * 64,
    )
    assert identity.body()["contract_bundle_sha256"] == bundle.sha256


@pytest.mark.parametrize("kwargs", [
    {"dataset_sha256": "bad"}, {"universe": ()}, {"feature_ids": ()},
    {"data_cutoff_utc": datetime(2026, 11, 29, 10)},
])
def test_data_contract_rejects_unpinned_or_invalid_schema_fields(kwargs):
    with pytest.raises(ExperimentContractError):
        data_contract(**kwargs)


@pytest.mark.parametrize("kwargs", [
    {"includes_costs": 1}, {"definition": " "},
])
def test_reward_contract_requires_explicit_typed_definition(kwargs):
    with pytest.raises(ExperimentContractError):
        reward_contract(**kwargs)


@pytest.mark.parametrize("kwargs", [
    {"method": "RANDOM_GUESS"}, {"minimum_observations": 0},
    {"embargo_sessions": -1}, {"cost_model_sha256": "bad"},
])
def test_protocol_contract_rejects_unsupported_or_unpinned_evaluation_setup(kwargs):
    with pytest.raises(ExperimentContractError):
        protocol_contract(**kwargs)


def test_contract_bundle_requires_reward_and_protocol_metric_alignment():
    with pytest.raises(ExperimentContractError, match="primary metrics must match"):
        ExperimentContractBundle(data_contract(), reward_contract(primary_metric="gross_return"),
                                 protocol_contract())
