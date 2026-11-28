from __future__ import annotations

from pathlib import Path

from financial_brain.execution import order_policy
from financial_brain.forward_edge.persistent_killswitch import KILL_REASONS
from financial_brain.risk.killswitch import Limits


ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "docs/edge-program/paper-operations-kill-switch-runbook.md"


def test_read_only_ops_runbook_covers_implemented_kill_switch_contract() -> None:
    text = " ".join(RUNBOOK.read_text(encoding="utf-8").split())
    limits = Limits()

    assert "fb forward preflight --json" in text
    assert "fb forward report --as-of YYYY-MM-DD" in text
    assert "fb live status" in text
    assert f"{limits.reduce_drawdown:.0%}" in text
    assert f"{limits.max_drawdown:.0%}" in text
    assert f"{limits.max_daily_loss:.0%}" in text
    assert f"{limits.max_stale_sessions}" in text
    assert f"{limits.cost_overrun:g}x" in text
    for reason in KILL_REASONS:
        assert reason in text
    assert order_policy.PHYSICAL_ORDERS_ENABLED is False
    assert "does not automatically liquidate" in text
    assert "not one cross-desk/account control plane" in text
