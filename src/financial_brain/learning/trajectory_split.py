"""Chronological group-aware trajectory splits with forward-reward embargoes."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Mapping

from .trajectory import Transition, TransitionEvidence, TransitionRewardEligibility


class TrajectorySplitError(ValueError):
    """Invalid split boundaries, correlated event groups, or reward maturity clocks."""


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise TrajectorySplitError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class TrajectorySplitConfig:
    train_end_at: datetime
    validation_start_at: datetime
    validation_end_at: datetime
    test_start_at: datetime
    test_end_at: datetime
    embargo_seconds: int

    def __post_init__(self) -> None:
        names = ("train_end_at", "validation_start_at", "validation_end_at",
                 "test_start_at", "test_end_at")
        for name in names:
            object.__setattr__(self, name, _aware(getattr(self, name), name))
        if not (self.train_end_at <= self.validation_start_at
                < self.validation_end_at <= self.test_start_at < self.test_end_at):
            raise TrajectorySplitError("train/validation/test time windows must be ordered and non-overlapping")
        if type(self.embargo_seconds) is not int or self.embargo_seconds < 0:
            raise TrajectorySplitError("forward reward embargo must be nonnegative seconds")


@dataclass(frozen=True, slots=True)
class PurgedTransition:
    transition: Transition
    group_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class TrajectorySplit:
    train: tuple[Transition, ...]
    validation: tuple[Transition, ...]
    test: tuple[Transition, ...]
    purged: tuple[PurgedTransition, ...]
    group_by_decision: Mapping[str, str]
    group_counts: Mapping[str, int]
    config: TrajectorySplitConfig
    manifest_sha256: str
    report_sha256: str


def _phase(row: Transition, cfg: TrajectorySplitConfig) -> str:
    timestamp = row.action_decision_ts
    if timestamp < cfg.train_end_at:
        return "train"
    if cfg.validation_start_at <= timestamp < cfg.validation_end_at:
        return "validation"
    if cfg.test_start_at <= timestamp < cfg.test_end_at:
        return "test"
    return "gap_or_outside"


def split_trajectories(
    transitions: tuple[Transition, ...], *,
    reward_eligibility: tuple[TransitionRewardEligibility, ...],
    config: TrajectorySplitConfig,
    event_group_by_decision: Mapping[str, str] | None = None,
) -> TrajectorySplit:
    """Assign correlated event groups to one latest split and embargo overlap.

    The default correlation group is the exchange session ID, preventing rows
    from different accounts or instruments in one market session from crossing
    the evaluation boundary. Callers may supply a broader frozen event-group ID
    per decision to connect multi-session/account correlated events. A group is
    assigned only to its latest split; earlier rows in it are purged.
    """
    if not isinstance(config, TrajectorySplitConfig):
        raise TrajectorySplitError("typed frozen time-split config is required")
    if not isinstance(transitions, tuple) or not transitions or any(
        not isinstance(row, Transition) for row in transitions
    ):
        raise TrajectorySplitError("nonempty typed transitions are required")
    if not isinstance(reward_eligibility, tuple) or any(
        not isinstance(row, TransitionRewardEligibility) for row in reward_eligibility
    ):
        raise TrajectorySplitError("typed rights/quote eligibility receipts are required")
    if len({row.decision_id for row in transitions}) != len(transitions):
        raise TrajectorySplitError("decision IDs must be unique")
    receipts = {row.decision_id: row for row in reward_eligibility}
    if len(receipts) != len(reward_eligibility) or set(receipts) != {
        row.decision_id for row in transitions
    }:
        raise TrajectorySplitError("every transition requires exactly one eligibility receipt")
    supplied_groups = event_group_by_decision or {}
    unknown_decisions = set(supplied_groups) - {row.decision_id for row in transitions}
    if unknown_decisions:
        raise TrajectorySplitError("event-group map contains unknown decisions")
    rows_by_group: dict[str, list[Transition]] = {}
    groups: dict[str, str] = {}
    for row in transitions:
        receipt = receipts[row.decision_id]
        if receipt.transition_sha256 != row.row_sha256 or not receipt.eligible:
            raise TrajectorySplitError("split row is not bound to eligible rights/quote evidence")
        if row.reward is None or row.reward_matured_at is None:
            raise TrajectorySplitError("split requires resolved outcome maturity timestamps")
        if row.evidence in {TransitionEvidence.SYNTHETIC_STRESS,
                            TransitionEvidence.DETERMINISTIC_FIXTURE}:
            raise TrajectorySplitError("synthetic/fixture rows cannot establish prospective split evidence")
        group = supplied_groups.get(row.decision_id, row.episode.session_id)
        if not isinstance(group, str) or not group.strip():
            raise TrajectorySplitError("correlation event group IDs must be nonempty strings")
        groups[row.decision_id] = group
        rows_by_group.setdefault(group, []).append(row)

    split_rows: dict[str, list[Transition]] = {"train": [], "validation": [], "test": []}
    purged: list[PurgedTransition] = []
    counts: Counter[str] = Counter()
    train_label_cutoff = config.validation_start_at - timedelta(seconds=config.embargo_seconds)
    validation_label_cutoff = config.test_start_at - timedelta(seconds=config.embargo_seconds)
    rank = {"gap_or_outside": 0, "train": 1, "validation": 2, "test": 3}
    for group_id, group_rows in rows_by_group.items():
        group_rows.sort(key=lambda row: (row.action_decision_ts, row.decision_id))
        phases = [_phase(row, config) for row in group_rows]
        assigned_phase = max(phases, key=rank.__getitem__)
        counts[assigned_phase] += 1
        for row, phase in zip(group_rows, phases, strict=True):
            if phase != assigned_phase or phase == "gap_or_outside":
                purged.append(PurgedTransition(row, group_id, "CORRELATED_EVENT_GROUP_ASSIGNED_TO_LATER_SPLIT"))
                continue
            matured = row.reward_matured_at
            assert matured is not None
            if phase == "train" and matured >= train_label_cutoff:
                purged.append(PurgedTransition(row, group_id, "FORWARD_REWARD_OVERLAPS_VALIDATION_EMBARGO"))
            elif phase == "validation" and matured >= validation_label_cutoff:
                purged.append(PurgedTransition(row, group_id, "FORWARD_REWARD_OVERLAPS_TEST_EMBARGO"))
            else:
                split_rows[phase].append(row)
    for values in split_rows.values():
        values.sort(key=lambda row: (row.action_decision_ts, row.decision_id))
    if not split_rows["train"] or not split_rows["validation"] or not split_rows["test"]:
        raise TrajectorySplitError("purging left one or more chronological splits empty")
    split_group_sets = {
        name: {groups[row.decision_id] for row in values}
        for name, values in split_rows.items()
    }
    if (split_group_sets["train"] & split_group_sets["validation"]
            or split_group_sets["train"] & split_group_sets["test"]
            or split_group_sets["validation"] & split_group_sets["test"]):
        raise TrajectorySplitError("correlated event groups must not span splits")
    manifest = {
        "schema": "fb.learning.chronological_group_split.v1",
        "config": {name: getattr(config, name).isoformat()
                   if isinstance(getattr(config, name), datetime)
                   else getattr(config, name) for name in config.__dataclass_fields__},
        "event_group_by_decision": dict(sorted(groups.items())),
        "train_hashes": [row.row_sha256 for row in split_rows["train"]],
        "validation_hashes": [row.row_sha256 for row in split_rows["validation"]],
        "test_hashes": [row.row_sha256 for row in split_rows["test"]],
        "purged": [(row.transition.row_sha256, row.group_id, row.reason) for row in purged],
    }
    manifest_sha = hashlib.sha256(json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    report = {
        "manifest_sha256": manifest_sha,
        "counts": {name: len(values) for name, values in split_rows.items()},
        "group_counts": dict(sorted(counts.items())),
        "purged_count": len(purged),
    }
    report_sha = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    return TrajectorySplit(
        tuple(split_rows["train"]), tuple(split_rows["validation"]),
        tuple(split_rows["test"]), tuple(sorted(purged, key=lambda row: (
            row.transition.action_decision_ts, row.transition.decision_id))),
        MappingProxyType(groups), MappingProxyType(dict(counts)), config,
        manifest_sha, report_sha,
    )


__all__ = ["PurgedTransition", "TrajectorySplit", "TrajectorySplitConfig",
           "TrajectorySplitError", "split_trajectories"]
