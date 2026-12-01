from datetime import datetime, timezone
import sqlite3

import pytest

from financial_brain.learning.baseline_registry import (
    BaselineRegistry, BaselineRegistryError, BaselineSpec,
)


NOW = datetime(2026, 11, 30, 5, tzinfo=timezone.utc)


def spec(identifier: str) -> BaselineSpec:
    return BaselineSpec(identifier, "v1", "a" * 64, "b" * 64,
                        "c" * 64, "d" * 64, "e" * 64)


def register(registry: BaselineRegistry, baseline: BaselineSpec) -> None:
    registry.register(baseline, event_id=f"register-{baseline.baseline_id}",
                      actor_id="researcher-1", actor_type="HUMAN_RESEARCHER",
                      evidence_sha256="f" * 64, occurred_at=NOW)


def pin(registry: BaselineRegistry, baseline_id: str, *, event_id: str,
        replace_from: str | None = None) -> bool:
    return registry.pin_champion(
        baseline_id, event_id=event_id, actor_id="reviewer-1",
        approval_sha256="1" * 64, evidence_sha256="2" * 64,
        occurred_at=NOW, replace_from=replace_from,
    )


def test_baseline_registry_pins_and_audits_champion_without_training_metrics(tmp_path):
    registry = BaselineRegistry(tmp_path / "baselines.sqlite3")
    first = spec("baseline-a")
    second = spec("baseline-b")
    register(registry, first)
    register(registry, second)
    assert registry.register(first, event_id="register-baseline-a", actor_id="researcher-1",
                             actor_type="HUMAN_RESEARCHER", evidence_sha256="f" * 64,
                             occurred_at=NOW) is False
    assert pin(registry, first.baseline_id, event_id="champion-a") is True
    current = registry.current_champion()
    assert current is not None and current.baseline_id == first.baseline_id
    assert current.actor_type == "HUMAN_REVIEWER"
    assert current.approval_sha256 == "1" * 64
    assert registry.verify()
    registry.close()


def test_champion_replacement_requires_exact_previous_label_and_reviewer_receipt(tmp_path):
    registry = BaselineRegistry(tmp_path / "baselines.sqlite3")
    register(registry, spec("baseline-a"))
    register(registry, spec("baseline-b"))
    pin(registry, "baseline-a", event_id="champion-a")
    with pytest.raises(BaselineRegistryError, match="exact current champion"):
        pin(registry, "baseline-b", event_id="bad-replacement", replace_from="baseline-x")
    assert pin(registry, "baseline-b", event_id="champion-b", replace_from="baseline-a")
    assert pin(registry, "baseline-b", event_id="champion-b", replace_from="baseline-a") is False
    current = registry.current_champion()
    assert current is not None and current.baseline_id == "baseline-b"
    assert current.prior_champion_id == "baseline-a"
    assert registry.verify()
    registry.close()


def test_unregistered_baseline_cannot_be_pinned_and_records_are_append_only(tmp_path):
    registry = BaselineRegistry(tmp_path / "baselines.sqlite3")
    with pytest.raises(BaselineRegistryError, match="registered baseline"):
        pin(registry, "missing", event_id="champion-missing")
    register(registry, spec("baseline-a"))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        registry._con.execute("UPDATE baseline_specs SET spec_json='{}' WHERE baseline_id='baseline-a'")
    registry._con.rollback()
    assert registry.verify()
    registry.close()
