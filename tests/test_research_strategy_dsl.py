from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest

from financial_brain.agents.research_strategy_dsl import (
    DATA_SCHEMA,
    REGISTRY_SHA256,
    ResearchDSLValidationError,
    STATIC_IMPORTS,
    compile_expression,
    compile_strategy_dsl,
    evaluate_strategy_dsl,
    validate_program,
)


CONTRACT_SHA = "e" * 64


def program(entry: str = "(return_1d > 0.01) and (volume > 1000)",
            exit_expression: str = "close < vwap") -> dict:
    return compile_strategy_dsl(strategy_id="dsl-test-v1", entry_expression=entry,
                                exit_expression=exit_expression,
                                evaluation_contract_sha256=CONTRACT_SHA)


def columns() -> dict[str, list[float]]:
    return {
        "return_1d": [0.02, 0.0, 0.03, -0.01],
        "volume": [2000.0, 3000.0, 500.0, 4000.0],
        "close": [101.0, 98.0, 105.0, 99.0],
        "vwap": [100.0, 99.0, 104.0, 100.0],
    }


def test_compiler_binds_contract_and_static_primitive_registry() -> None:
    compiled = program()
    verified = validate_program(compiled)
    assert verified == compiled
    assert compiled["registry_sha256"] == REGISTRY_SHA256
    assert STATIC_IMPORTS == {"numpy": np.__version__, "operator": "python-standard-library"}
    assert compiled["evaluation_contract_sha256"] == CONTRACT_SHA
    assert len(compiled["program_sha256"]) == 64
    assert "python" not in json.dumps(compiled).lower()


def test_interpreter_generates_only_boolean_masks_from_scoped_numeric_columns() -> None:
    result = evaluate_strategy_dsl(program(), columns())
    np.testing.assert_array_equal(result["entry_mask"], [True, False, False, False])
    np.testing.assert_array_equal(result["exit_mask"], [False, True, False, True])
    assert result["row_count"] == 4
    assert result["execution_allowed"] is False
    assert result["market_access"] is False
    assert result["pnl_computed"] is False
    assert result["entry_mask_sha256"] == hashlib.sha256(result["entry_mask"].tobytes()).hexdigest()


@pytest.mark.parametrize("expression", [
    "__import__('os')",
    "open('secret.txt')",
    "eval('1 + 1')",
    "close.__class__",
    "close[0]",
    "[x for x in close]",
    "lambda x: x",
    "close ** 2",
    "np.array(close)",
    "min(close)",
    "close is None",
    "(x := close)",
])
def test_compiler_rejects_host_python_execution_and_unpinned_syntax(expression: str) -> None:
    with pytest.raises(ResearchDSLValidationError):
        compile_expression(expression)


def test_compiler_rejects_unknown_features_and_nonfinite_literals() -> None:
    with pytest.raises(ResearchDSLValidationError, match="pinned registry"):
        compile_expression("account_balance > 0")
    with pytest.raises(ResearchDSLValidationError, match="finite"):
        compile_expression("return_1d > 1e999")
    with pytest.raises(ResearchDSLValidationError, match="finite"):
        compile_expression("close > " + ("9" * 1000))


def test_compiler_enforces_expression_size_and_nesting_limits() -> None:
    with pytest.raises(ResearchDSLValidationError, match="characters"):
        compile_expression("close > 0 " + (" " * 4096))
    deeply_nested = "not " * 30 + "(close > 0)"
    with pytest.raises(ResearchDSLValidationError, match="nesting limit"):
        compile_expression(deeply_nested)


def test_program_hash_and_registry_tampering_are_rejected() -> None:
    changed_hash = program()
    changed_hash["program_sha256"] = "0" * 64
    with pytest.raises(ResearchDSLValidationError, match="program hash mismatch"):
        validate_program(changed_hash)

    changed_registry = program()
    changed_registry["registry_sha256"] = "0" * 64
    body = {key: value for key, value in changed_registry.items() if key != "program_sha256"}
    changed_registry["program_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    with pytest.raises(ResearchDSLValidationError, match="primitive registry"):
        validate_program(changed_registry)


def test_rehashed_malicious_program_is_still_rejected_by_semantic_validation() -> None:
    forged = program()
    forged["entry"] = {"kind": "call", "name": "__import__", "args": [
        {"kind": "literal", "value": "os"}
    ]}
    body = {key: value for key, value in forged.items() if key != "program_sha256"}
    forged["program_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    with pytest.raises(ResearchDSLValidationError, match="function call is not allowlisted"):
        evaluate_strategy_dsl(forged, columns())


def test_input_snapshot_rejects_unknown_features_missing_columns_and_misalignment() -> None:
    with pytest.raises(ResearchDSLValidationError, match="outside the pinned"):
        evaluate_strategy_dsl(program(), {**columns(), "account_balance": [1, 2, 3, 4]})
    missing = columns()
    missing.pop("volume")
    with pytest.raises(ResearchDSLValidationError, match="missing"):
        evaluate_strategy_dsl(program(), missing)
    mismatch = columns()
    mismatch["volume"] = [1000.0]
    with pytest.raises(ResearchDSLValidationError, match="same row count"):
        evaluate_strategy_dsl(program(), mismatch)


@pytest.mark.parametrize("bad_series", [[1.0, float("nan")], [1.0, float("inf")], [1.0, "2"]])
def test_input_snapshot_rejects_nonfinite_or_non_numeric_values(bad_series) -> None:
    with pytest.raises(ResearchDSLValidationError):
        evaluate_strategy_dsl(program("close > 0", "close < 10"), {"close": bad_series})


def test_invalid_arithmetic_is_rejected_even_if_comparison_would_hide_it() -> None:
    with pytest.raises(ResearchDSLValidationError, match="invalid numeric operation"):
        evaluate_strategy_dsl(program("close / (volume - volume) > 0", "close < 10"),
                              {"close": [1.0, 2.0], "volume": [100.0, 200.0]})


def test_program_must_be_bound_to_valid_contract_digest() -> None:
    with pytest.raises(ResearchDSLValidationError, match="SHA-256"):
        compile_strategy_dsl(strategy_id="dsl-test-v1", entry_expression="close > 0",
                             exit_expression="close < 0", evaluation_contract_sha256="bad")


def test_cli_compile_and_evaluate_write_planning_only_summary(capsys, tmp_path) -> None:
    from financial_brain.cli import main

    program_path = tmp_path / "program.json"
    data_path = tmp_path / "data.json"
    report_path = tmp_path / "report.json"
    assert main(["research-dsl", "compile", "--strategy-id", "dsl-cli-v1",
                 "--contract-sha256", CONTRACT_SHA, "--entry", "close > vwap",
                 "--exit", "close < vwap", "--output", str(program_path)]) == 0
    data_path.write_text(json.dumps({"schema": DATA_SCHEMA, "columns": {
        "close": [101.0, 99.0], "vwap": [100.0, 100.0],
    }}), encoding="utf-8")
    assert main(["research-dsl", "evaluate", "--program", str(program_path), "--data", str(data_path),
                 "--output", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema"] == "fb.research-dsl-evaluation.v1"
    assert report["entry_signal_count"] == 1
    assert report["exit_signal_count"] == 1
    assert report["execution_allowed"] is False
    assert report["market_access"] is False
    assert report["pnl_computed"] is False
    assert "entry_mask" not in report and "pnl" not in report
    assert capsys.readouterr().err == ""


def test_cli_rejects_invalid_program_and_data_schema(capsys, tmp_path) -> None:
    from financial_brain.cli import main

    program_path = tmp_path / "program.json"
    data_path = tmp_path / "data.json"
    program_path.write_text("{}", encoding="utf-8")
    data_path.write_text(json.dumps({"schema": "wrong", "columns": {"close": [1.0]}}), encoding="utf-8")
    assert main(["research-dsl", "evaluate", "--program", str(program_path), "--data", str(data_path)]) == 2
    assert "failed" in capsys.readouterr().err


def test_checked_in_synthetic_program_and_data_fixture_are_executable() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    example_program = json.loads((root / "docs/research/examples/strategy-dsl-breakout.v1.json").read_text(
        encoding="utf-8"))
    example_data = json.loads((root / "docs/research/examples/strategy-dsl-data.v1.json").read_text(
        encoding="utf-8"))
    assert example_data["schema"] == DATA_SCHEMA
    result = evaluate_strategy_dsl(example_program, example_data["columns"])
    assert int(result["entry_mask"].sum()) == 1
    assert int(result["exit_mask"].sum()) == 2
    assert result["pnl_computed"] is False
