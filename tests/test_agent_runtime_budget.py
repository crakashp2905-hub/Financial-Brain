import time

import pytest

from financial_brain.agents.research_campaign import Campaign
from financial_brain.agents.runtime_budget import (
    ResearchRuntimeBudget,
    ResearchRuntimeLimits,
    RuntimeBudgetError,
)


def limits(**changes):
    values = {"cpu_seconds": 10.0, "gpu_seconds": 10.0, "wall_seconds": 10.0,
              "disk_bytes": 1024, "trial_count": 2}
    values.update(changes)
    return ResearchRuntimeLimits(**values)


def test_campaign_stops_new_fixture_trials_when_trial_budget_is_exhausted(tmp_path):
    budget = ResearchRuntimeBudget(limits(trial_count=1), tmp_path)
    campaign = Campaign(runtime_budget=budget)
    assert campaign.authorize("RUN_FIXTURE_BACKTEST")
    assert not campaign.authorize("RUN_FIXTURE_BACKTEST")
    assert budget.halted
    assert campaign.events[-1]["kind"] == "BUDGET_EXHAUSTED"
    assert campaign.events[-1]["payload"]["reason_code"] == "TRIAL_BUDGET_EXHAUSTED"


def test_wall_time_and_gpu_budget_exhaustion_halt_the_campaign(tmp_path):
    wall_budget = ResearchRuntimeBudget(limits(wall_seconds=0.01), tmp_path)
    time.sleep(0.02)
    with pytest.raises(RuntimeBudgetError, match="WALL_TIME_BUDGET_EXHAUSTED"):
        wall_budget.check()

    gpu_budget = ResearchRuntimeBudget(limits(gpu_seconds=0.5), tmp_path)
    with pytest.raises(RuntimeBudgetError, match="GPU_BUDGET_EXHAUSTED"):
        gpu_budget.report_gpu_seconds(0.5)


def test_cpu_and_scratch_disk_budget_exhaustion_fail_closed(tmp_path):
    cpu_budget = ResearchRuntimeBudget(limits(cpu_seconds=1e-6), tmp_path)
    for _ in range(1_000_000):
        pass
    with pytest.raises(RuntimeBudgetError, match="CPU_BUDGET_EXHAUSTED"):
        cpu_budget.check()

    disk_budget = ResearchRuntimeBudget(limits(disk_bytes=8), tmp_path)
    (tmp_path / "oversized.bin").write_bytes(b"x" * 9)
    with pytest.raises(RuntimeBudgetError, match="SCRATCH_DISK_BUDGET_EXHAUSTED"):
        disk_budget.check()


@pytest.mark.parametrize("field,value", [
    ("cpu_seconds", 0), ("gpu_seconds", -1), ("wall_seconds", float("inf")),
    ("disk_bytes", 0), ("trial_count", True),
])
def test_resource_limits_must_be_positive_and_finite(field, value):
    with pytest.raises(ValueError):
        limits(**{field: value})


def test_runtime_budget_rejects_bad_gpu_measurements_and_scratch_directory(tmp_path):
    budget = ResearchRuntimeBudget(limits(), tmp_path)
    with pytest.raises(ValueError, match="GPU seconds"):
        budget.report_gpu_seconds(float("nan"))
    with pytest.raises(ValueError, match="must exist"):
        ResearchRuntimeBudget(limits(), tmp_path / "missing")
