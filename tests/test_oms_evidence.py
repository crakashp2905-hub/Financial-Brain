from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from financial_brain.execution.oms import evidence


class _Journal:
    def __init__(self, events: list[dict], orders: list[SimpleNamespace], *, chain_ok: bool = True):
        self._events = events
        self._orders = orders
        self._chain_ok = chain_ok

    def events(self) -> list[dict]:
        return self._events

    def orders(self, *, states: set[str]) -> list[SimpleNamespace]:
        return [order for order in self._orders if order.state in states]

    def verify(self) -> dict:
        return {"ok": self._chain_ok}


def _event(event: str, at: str, *, day: str | None = None) -> dict:
    return {"event": event, "at": at, "payload": {"day": day}}


def test_gather_derives_rollout_evidence_from_journal_and_finite_shortfalls(tmp_path: Path,
                                                                           monkeypatch) -> None:
    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return cls(2026, 11, 28)

    monkeypatch.setattr(evidence, "date", FixedDate)
    stage = tmp_path / "stage.json"
    stage.write_text('{"stage": 2, "since": "2026-11-01"}', encoding="utf-8")
    journal = _Journal(
        [
            _event("SUBMITTED", "2026-11-02T09:00:00+05:30"),
            _event("BROKER_UPDATE", "2026-11-02T09:01:00+05:30"),
            _event("SUBMITTED", "2026-11-03T09:00:00+05:30"),
            _event("REHEARSAL_SESSION", "2026-11-03T15:00:00+05:30", day="2026-11-03"),
            _event("REHEARSAL_SESSION", "2026-11-04T15:00:00+05:30", day="2026-11-04"),
            _event("RECONCILE_MISMATCH", "2026-11-05T10:00:00+05:30"),
            _event("KILL_SWITCH_TRIPPED", "2026-11-20T10:00:00+05:30"),
            _event("SUBMITTED", "2026-10-31T09:00:00+05:30"),
            _event("KILL_SWITCH_TRIPPED", "2026-11-01T10:00:00+05:30"),
        ],
        [
            SimpleNamespace(state="FILLED", filled_qty=2, strategy="alpha", day="2026-11-02"),
            SimpleNamespace(state="PARTIAL", filled_qty=1, strategy="alpha", day="2026-11-03"),
            SimpleNamespace(state="CANCELLED", filled_qty=0, strategy="alpha", day="2026-11-04"),
            SimpleNamespace(state="FILLED", filled_qty=1, strategy="other", day="2026-11-04"),
            SimpleNamespace(state="FILLED", filled_qty=1, strategy="alpha", day="2026-10-31"),
        ],
    )

    result = evidence.gather(
        journal, strategy="alpha", verdict="CONFIRMED", runbook_read=True,
        oos_verdict="CONFIRMED", shortfall_ratios=[1.2, None, float("nan"), 2.4],
        stage_path=stage,
    )

    assert result["paper_oms_sessions"] == 2
    assert result["journal_chain_ok"] is True
    assert result["sessions_at_stage"] == 2
    assert result["filled_orders_at_stage"] == 2
    assert result["reconciliation_mismatches"] == 1
    assert result["kill_switch_trips_last_10"] == 1
    assert result["median_shortfall_over_model_max"] == pytest.approx(1.8)
    assert result["live_inside_backtest_band"] is True
    assert result["gathered_at"]


def test_gather_keeps_missing_readiness_evidence_explicit(tmp_path: Path) -> None:
    journal = _Journal([], [], chain_ok=False)
    result = evidence.gather(journal, strategy="alpha", verdict="PENDING", stage_path=tmp_path / "absent.json")

    assert result["paper_oms_sessions"] == 0
    assert result["journal_chain_ok"] is False
    assert result["runbook_read_by_owner"] is False
    assert result["sessions_at_stage"] == 0
    assert result["filled_orders_at_stage"] == 0
    assert result["reconciliation_mismatches"] == 0
    assert result["kill_switch_trips_last_10"] == 0
    assert result["median_shortfall_over_model_max"] is None
    assert result["live_inside_backtest_band"] is None


def test_gather_only_uses_rehearsal_days_and_does_not_treat_them_as_live_sessions(tmp_path: Path) -> None:
    journal = _Journal([_event("REHEARSAL_SESSION", "2026-11-20T15:00:00+05:30", day="2026-11-20")], [])
    result = evidence.gather(journal, strategy="alpha", verdict="CANDIDATE",
                             shortfall_ratios=[], stage_path=tmp_path / "missing.json")
    assert result["paper_oms_sessions"] == 1
    assert result["sessions_at_stage"] == 0
    assert result["live_inside_backtest_band"] is None
