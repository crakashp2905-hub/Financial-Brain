"""Typed, content-addressed schemas for research data, reward, and evaluation protocol."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_METHODS = frozenset({"WALK_FORWARD", "PURGED_KFOLD", "EXPANDING_WINDOW", "FIXED_HOLDOUT"})


class ExperimentContractError(ValueError):
    """A pinned data, reward, or evaluation protocol contract is invalid."""


def _text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ExperimentContractError(f"{name} is required")


def _hash(value: str, name: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ExperimentContractError(f"{name} must be a lowercase SHA-256")


def _unique(values: tuple[str, ...], name: str) -> None:
    if (not isinstance(values, tuple) or not values
            or any(not isinstance(value, str) or not value.strip() for value in values)
            or len(values) != len(set(values))):
        raise ExperimentContractError(f"{name} must be a nonempty tuple of unique strings")


def _digest(body: dict[str, object]) -> str:
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DataContract:
    dataset_id: str
    dataset_version: str
    dataset_sha256: str
    market: str
    universe: tuple[str, ...]
    bar_interval: str
    feature_ids: tuple[str, ...]
    feature_schema_sha256: str
    source_rights_sha256: str
    data_cutoff_utc: datetime

    def __post_init__(self) -> None:
        for name in ("dataset_id", "dataset_version", "market", "bar_interval"):
            _text(getattr(self, name), name)
        for name in ("dataset_sha256", "feature_schema_sha256", "source_rights_sha256"):
            _hash(getattr(self, name), name)
        _unique(self.universe, "universe")
        _unique(self.feature_ids, "feature_ids")
        stamp = self.data_cutoff_utc
        if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ExperimentContractError("data_cutoff_utc must be timezone-aware")
        object.__setattr__(self, "data_cutoff_utc", stamp.astimezone(timezone.utc))

    def body(self) -> dict[str, object]:
        value = asdict(self)
        value.update({"schema_id": "fb.data-contract.v1", "universe": sorted(self.universe),
                      "feature_ids": sorted(self.feature_ids),
                      "data_cutoff_utc": self.data_cutoff_utc.isoformat()})
        return value

    @property
    def sha256(self) -> str:
        return _digest(self.body())


@dataclass(frozen=True, slots=True)
class RewardContract:
    reward_id: str
    version: str
    definition: str
    primary_metric: str
    horizon: str
    includes_costs: bool

    def __post_init__(self) -> None:
        for name in ("reward_id", "version", "definition", "primary_metric", "horizon"):
            _text(getattr(self, name), name)
        if not isinstance(self.includes_costs, bool):
            raise ExperimentContractError("includes_costs must be an explicit boolean")

    def body(self) -> dict[str, object]:
        return {"schema_id": "fb.reward-contract.v1", **asdict(self)}

    @property
    def sha256(self) -> str:
        return _digest(self.body())


@dataclass(frozen=True, slots=True)
class ProtocolContract:
    protocol_id: str
    version: str
    method: str
    primary_metric: str
    minimum_observations: int
    train_window_sessions: int
    test_window_sessions: int
    embargo_sessions: int
    multiple_testing_family: str
    cost_model_sha256: str
    code_sha256: str

    def __post_init__(self) -> None:
        for name in ("protocol_id", "version", "primary_metric", "multiple_testing_family"):
            _text(getattr(self, name), name)
        if self.method not in _METHODS:
            raise ExperimentContractError("unsupported evaluation protocol method")
        for name in ("minimum_observations", "train_window_sessions", "test_window_sessions"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ExperimentContractError(f"{name} must be a positive integer")
        if isinstance(self.embargo_sessions, bool) or not isinstance(self.embargo_sessions, int) \
                or self.embargo_sessions < 0:
            raise ExperimentContractError("embargo_sessions must be a nonnegative integer")
        for name in ("cost_model_sha256", "code_sha256"):
            _hash(getattr(self, name), name)

    def body(self) -> dict[str, object]:
        return {"schema_id": "fb.experiment-protocol.v1", **asdict(self)}

    @property
    def sha256(self) -> str:
        return _digest(self.body())


@dataclass(frozen=True, slots=True)
class ExperimentContractBundle:
    data: DataContract
    reward: RewardContract
    protocol: ProtocolContract

    def __post_init__(self) -> None:
        if not isinstance(self.data, DataContract) or not isinstance(self.reward, RewardContract) \
                or not isinstance(self.protocol, ProtocolContract):
            raise ExperimentContractError("typed data, reward, and protocol contracts are required")
        if self.reward.primary_metric != self.protocol.primary_metric:
            raise ExperimentContractError("reward and protocol primary metrics must match")

    def body(self) -> dict[str, object]:
        return {"schema_id": "fb.experiment-contract-bundle.v1", "data_sha256": self.data.sha256,
                "reward_sha256": self.reward.sha256, "protocol_sha256": self.protocol.sha256}

    @property
    def sha256(self) -> str:
        return _digest(self.body())
