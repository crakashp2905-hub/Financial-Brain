from datetime import datetime, timezone
import hashlib
import json

from financial_brain.research.failure_memory import (
    FailureMemory, FailureRecord, exact_variant_sha256, import_four_node_grid,
)


AT = datetime(2026, 11, 30, tzinfo=timezone.utc)


def _record(identifier: str, variant_hash: str, *, quality: str = "DIRECT",
            penalty: bool = True) -> FailureRecord:
    evidence = hashlib.sha256(identifier.encode()).hexdigest()
    return FailureRecord(identifier, "intraday", variant_hash, "b" * 64,
                         "NEGATIVE_AFTER_COSTS", "net expectancy below costs", evidence,
                         evidence, AT, quality, penalty)


def test_penalizes_only_exact_repeats_and_preserves_reason(tmp_path):
    exact = exact_variant_sha256("intraday", {"entry": "breakout", "period": 5})
    novel = exact_variant_sha256("intraday", {"entry": "mean_reversion", "period": 5})
    with FailureMemory(tmp_path / "failure.sqlite") as memory:
        memory.record(_record("fail-1", exact))
        assert memory.penalty(exact) == 0.5
        assert memory.penalty(novel) == 1.0
        assert memory.adjust_priority(12.0, exact) == 6.0
        assert memory.adjust_priority(12.0, novel) == 12.0
        memory.record(_record("fail-2", exact))
        assert memory.penalty(exact) == 1 / 3
        assert memory.reasons(exact)[0]["reason"] == "net expectancy below costs"
        assert memory.audit()


def test_summary_only_evidence_cannot_apply_repeat_penalty(tmp_path):
    summary_variant = "c" * 64
    with FailureMemory(tmp_path / "failure.sqlite") as memory:
        memory.record(_record("summary", summary_variant, quality="SUMMARY_ONLY", penalty=False))
        assert memory.penalty(summary_variant) == 1.0


def test_imports_all_128_failed_variants_with_contamination_disclosed(tmp_path):
    source = tmp_path / "grid.json"
    rows = []
    for index in range(128):
        choices = {"reading": str(index)}
        rows.append({"code": f"V{index:07}", "choices": choices,
                     "DISCOVERY": {"mean_net_bps": -1.0, "n": 4},
                     "VALIDATION": {"mean_net_bps": -2.0, "n": 3},
                     "TEST": {"mean_net_bps": -3.0, "n": 2}})
    source.write_text(json.dumps({"variants": rows}), encoding="utf-8")
    db = tmp_path / "failure.sqlite"
    assert import_four_node_grid(source, db, recorded_at=AT) == 128
    with FailureMemory(db) as memory:
        assert memory.audit()
        first = exact_variant_sha256("four_node_india_v1", rows[0]["choices"])
        assert memory.penalty(first) == 0.5
        assert memory.reasons(first)[0]["details"]["test_period_status"] == "CONTAMINATED_EXPLORATORY_ONLY"
