"""Pure-data strategy DSL compiler/interpreter with a pinned primitive registry.

The parser accepts expressions, not Python modules. It emits a small JSON tree and the
interpreter evaluates only registered NumPy operations over caller-supplied numeric
columns. There is no ``eval``, ``exec``, import, filesystem, environment, network, broker,
or credential API in this module.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import re
from typing import Any

import numpy as np


SCHEMA = "fb.research-strategy-dsl.v1"
DATA_SCHEMA = "fb.research-dsl-data.v1"
LANGUAGE_VERSION = "1.0"
MAX_EXPRESSION_CHARS = 4096
MAX_AST_NODES = 128
MAX_DEPTH = 16
MAX_OBSERVATIONS = 250_000
MAX_COLUMNS = 64
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

FEATURE_REGISTRY = {
    "open": "numeric point-in-time open price",
    "high": "numeric point-in-time high price",
    "low": "numeric point-in-time low price",
    "close": "numeric point-in-time close price",
    "volume": "numeric point-in-time volume",
    "vwap": "numeric point-in-time VWAP",
    "atr_14": "precomputed 14-period ATR from prior-available bars",
    "return_1d": "precomputed prior-session return",
    "return_5d": "precomputed trailing five-session return",
    "nifty_return_1d": "precomputed prior-session Nifty return",
    "sector_return_1d": "precomputed prior-session sector return",
    "iv_rank_252": "precomputed point-in-time 252-session IV rank",
    "days_to_expiry": "point-in-time days to listed contract expiry",
}

_BINARY_AST = {
    ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div", ast.Mod: "mod",
}
_COMPARE_AST = {
    ast.Gt: "gt", ast.GtE: "gte", ast.Lt: "lt", ast.LtE: "lte",
    ast.Eq: "eq", ast.NotEq: "neq",
}
_UNARY_AST = {ast.UAdd: "pos", ast.USub: "neg", ast.Not: "not"}
_FUNCTIONS = frozenset({"abs", "min", "max"})
STATIC_IMPORTS = {"numpy": np.__version__, "operator": "python-standard-library"}
_REGISTRY = {
    "language_version": LANGUAGE_VERSION,
    "static_imports": STATIC_IMPORTS,
    "features": FEATURE_REGISTRY,
    "operators": sorted(["add", "sub", "mul", "div", "mod", "gt", "gte", "lt", "lte",
                          "eq", "neq", "pos", "neg", "not", "and", "or", "abs", "min", "max"]),
    "limits": {"max_expression_chars": MAX_EXPRESSION_CHARS, "max_ast_nodes": MAX_AST_NODES,
               "max_depth": MAX_DEPTH, "max_observations": MAX_OBSERVATIONS,
               "max_columns": MAX_COLUMNS},
}


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


REGISTRY_SHA256 = _sha256(_canonical(_REGISTRY))


class ResearchDSLValidationError(ValueError):
    """A strategy expression, program, or input series violates the restricted DSL."""


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ResearchDSLValidationError(f"{label} must be a stable ASCII identifier")
    return value


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ResearchDSLValidationError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _finite_number(value: int | float) -> bool:
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _compile_node(node: ast.AST, *, depth: int, counter: list[int]) -> dict[str, Any]:
    counter[0] += 1
    if counter[0] > MAX_AST_NODES:
        raise ResearchDSLValidationError(f"expression exceeds {MAX_AST_NODES} syntax nodes")
    if depth > MAX_DEPTH:
        raise ResearchDSLValidationError(f"expression exceeds nesting limit {MAX_DEPTH}")
    child_depth = depth + 1

    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool):
            return {"kind": "literal", "value": value}
        if isinstance(value, (int, float)) and not isinstance(value, bool) and _finite_number(value):
            return {"kind": "literal", "value": value}
        raise ResearchDSLValidationError("only finite numeric and boolean literals are permitted")
    if isinstance(node, ast.Name):
        if node.id not in FEATURE_REGISTRY:
            raise ResearchDSLValidationError(f"feature {node.id!r} is not in the pinned registry")
        return {"kind": "feature", "name": node.id}
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_AST:
        return {"kind": "binary", "op": _BINARY_AST[type(node.op)],
                "left": _compile_node(node.left, depth=child_depth, counter=counter),
                "right": _compile_node(node.right, depth=child_depth, counter=counter)}
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_AST:
        return {"kind": "unary", "op": _UNARY_AST[type(node.op)],
                "value": _compile_node(node.operand, depth=child_depth, counter=counter)}
    if isinstance(node, ast.Compare) and len(node.ops) == len(node.comparators) == 1:
        op_type = type(node.ops[0])
        if op_type not in _COMPARE_AST:
            raise ResearchDSLValidationError("comparison operator is not allowlisted")
        return {"kind": "compare", "op": _COMPARE_AST[op_type],
                "left": _compile_node(node.left, depth=child_depth, counter=counter),
                "right": _compile_node(node.comparators[0], depth=child_depth, counter=counter)}
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)) and len(node.values) >= 2:
        return {"kind": "logical", "op": "and" if isinstance(node.op, ast.And) else "or",
                "values": [_compile_node(item, depth=child_depth, counter=counter) for item in node.values]}
    if isinstance(node, ast.Call):
        if (not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS or node.keywords
                or not 1 <= len(node.args) <= 8):
            raise ResearchDSLValidationError("only positional abs/min/max calls with 1 to 8 arguments are allowed")
        name = node.func.id
        if name == "abs" and len(node.args) != 1:
            raise ResearchDSLValidationError("abs requires exactly one argument")
        if name in {"min", "max"} and len(node.args) < 2:
            raise ResearchDSLValidationError(f"{name} requires at least two arguments")
        return {"kind": "call", "name": name,
                "args": [_compile_node(item, depth=child_depth, counter=counter) for item in node.args]}
    raise ResearchDSLValidationError(f"syntax {type(node).__name__} is not permitted")


def compile_expression(source: str) -> dict[str, Any]:
    """Compile one expression into canonical JSON-only DSL nodes; never execute Python."""
    if not isinstance(source, str) or not source.strip():
        raise ResearchDSLValidationError("expression is required")
    if len(source) > MAX_EXPRESSION_CHARS:
        raise ResearchDSLValidationError(f"expression exceeds {MAX_EXPRESSION_CHARS} characters")
    try:
        parsed = ast.parse(source, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ResearchDSLValidationError("expression could not be parsed") from exc
    return _compile_node(parsed.body, depth=0, counter=[0])


def _validate_node(node: Any, *, depth: int, counter: list[int]) -> set[str]:
    counter[0] += 1
    if counter[0] > MAX_AST_NODES or depth > MAX_DEPTH:
        raise ResearchDSLValidationError("DSL program exceeds its pinned syntax limits")
    if not isinstance(node, dict) or not isinstance(node.get("kind"), str):
        raise ResearchDSLValidationError("each DSL node must be a typed JSON object")
    kind = node["kind"]
    child_depth = depth + 1
    if kind == "literal" and set(node) == {"kind", "value"}:
        value = node["value"]
        if isinstance(value, bool):
            return set()
        if isinstance(value, (int, float)) and not isinstance(value, bool) and _finite_number(value):
            return set()
        raise ResearchDSLValidationError("DSL literals must be finite numbers or booleans")
    if kind == "feature" and set(node) == {"kind", "name"}:
        name = node["name"]
        if not isinstance(name, str) or name not in FEATURE_REGISTRY:
            raise ResearchDSLValidationError("DSL feature is outside the pinned registry")
        return {name}
    if kind in {"binary", "compare"} and set(node) == {"kind", "op", "left", "right"}:
        allowed = {"binary": {"add", "sub", "mul", "div", "mod"},
                   "compare": {"gt", "gte", "lt", "lte", "eq", "neq"}}[kind]
        if node["op"] not in allowed:
            raise ResearchDSLValidationError(f"DSL {kind} operator is not allowlisted")
        return (_validate_node(node["left"], depth=child_depth, counter=counter)
                | _validate_node(node["right"], depth=child_depth, counter=counter))
    if kind == "unary" and set(node) == {"kind", "op", "value"}:
        if node["op"] not in {"pos", "neg", "not"}:
            raise ResearchDSLValidationError("DSL unary operator is not allowlisted")
        return _validate_node(node["value"], depth=child_depth, counter=counter)
    if kind == "logical" and set(node) == {"kind", "op", "values"}:
        if node["op"] not in {"and", "or"} or not isinstance(node["values"], list) or len(node["values"]) < 2:
            raise ResearchDSLValidationError("DSL logical nodes require and/or with at least two values")
        logical_features: set[str] = set()
        for value in node["values"]:
            logical_features |= _validate_node(value, depth=child_depth, counter=counter)
        return logical_features
    if kind == "call" and set(node) == {"kind", "name", "args"}:
        name, args = node["name"], node["args"]
        if (name not in _FUNCTIONS or not isinstance(args, list) or not 1 <= len(args) <= 8
                or (name == "abs" and len(args) != 1) or (name in {"min", "max"} and len(args) < 2)):
            raise ResearchDSLValidationError("DSL function call is not allowlisted")
        call_features: set[str] = set()
        for arg in args:
            call_features |= _validate_node(arg, depth=child_depth, counter=counter)
        return call_features
    raise ResearchDSLValidationError(f"malformed or unsupported DSL node kind {kind!r}")


def validate_program(program: Any) -> dict[str, Any]:
    """Validate a serialized program and return a canonical copy."""
    fields = {"schema", "language_version", "strategy_id", "evaluation_contract_sha256",
              "registry_sha256", "entry", "exit", "program_sha256"}
    if not isinstance(program, dict) or set(program) != fields or program.get("schema") != SCHEMA:
        raise ResearchDSLValidationError("strategy program must match the exact supported v1 schema")
    if program["language_version"] != LANGUAGE_VERSION:
        raise ResearchDSLValidationError("strategy DSL language version is unsupported")
    _identifier(program["strategy_id"], "strategy_id")
    _sha(program["evaluation_contract_sha256"], "evaluation_contract_sha256")
    if program["registry_sha256"] != REGISTRY_SHA256:
        raise ResearchDSLValidationError("program is bound to a different or unsupported primitive registry")
    features = _validate_node(program["entry"], depth=0, counter=[0])
    features |= _validate_node(program["exit"], depth=0, counter=[0])
    if not features:
        raise ResearchDSLValidationError("strategy must reference at least one registered market feature")
    body = {key: value for key, value in program.items() if key != "program_sha256"}
    expected_hash = _sha256(_canonical(body))
    if program["program_sha256"] != expected_hash:
        raise ResearchDSLValidationError("strategy program hash mismatch")
    return json.loads(_canonical(program))


def compile_strategy_dsl(
    *, strategy_id: str, entry_expression: str, exit_expression: str,
    evaluation_contract_sha256: str,
) -> dict[str, Any]:
    """Build an immutable DSL program tied to one preregistered evaluation contract."""
    _identifier(strategy_id, "strategy_id")
    _sha(evaluation_contract_sha256, "evaluation_contract_sha256")
    program: dict[str, Any] = {
        "schema": SCHEMA,
        "language_version": LANGUAGE_VERSION,
        "strategy_id": strategy_id,
        "evaluation_contract_sha256": evaluation_contract_sha256,
        "registry_sha256": REGISTRY_SHA256,
        "entry": compile_expression(entry_expression),
        "exit": compile_expression(exit_expression),
    }
    program["program_sha256"] = _sha256(_canonical(program))
    return validate_program(program)


def _evaluate_node(node: dict[str, Any], columns: dict[str, np.ndarray]) -> Any:
    kind = node["kind"]
    if kind == "literal":
        return node["value"]
    if kind == "feature":
        return columns[node["name"]]
    if kind == "binary":
        left = _evaluate_node(node["left"], columns)
        right = _evaluate_node(node["right"], columns)
        binary_operations: dict[str, Any] = {"add": np.add, "sub": np.subtract, "mul": np.multiply,
                     "div": np.divide, "mod": np.remainder}
        return binary_operations[node["op"]](left, right)
    if kind == "compare":
        left = _evaluate_node(node["left"], columns)
        right = _evaluate_node(node["right"], columns)
        comparison_operations: dict[str, Any] = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt,
                     "lte": operator.le, "eq": operator.eq, "neq": operator.ne}
        return comparison_operations[node["op"]](left, right)
    if kind == "unary":
        value = _evaluate_node(node["value"], columns)
        unary_operations: dict[str, Any] = {"pos": operator.pos, "neg": operator.neg, "not": np.logical_not}
        return unary_operations[node["op"]](value)
    if kind == "logical":
        values = [_evaluate_node(item, columns) for item in node["values"]]
        return np.logical_and.reduce(values) if node["op"] == "and" else np.logical_or.reduce(values)
    args = [_evaluate_node(item, columns) for item in node["args"]]
    if node["name"] == "abs":
        return np.abs(args[0])
    reducer = np.minimum.reduce if node["name"] == "min" else np.maximum.reduce
    return reducer(args)


def _signal_mask(expression: dict[str, Any], columns: dict[str, np.ndarray], row_count: int,
                 label: str) -> np.ndarray:
    try:
        with np.errstate(over="raise", divide="raise", invalid="raise"):
            value = _evaluate_node(expression, columns)
    except (FloatingPointError, OverflowError, ZeroDivisionError) as exc:
        raise ResearchDSLValidationError(f"{label} expression has an invalid numeric operation") from exc
    result = np.asarray(value)
    if result.ndim == 0 and result.dtype.kind == "b":
        return np.full(row_count, bool(result), dtype=np.bool_)
    if result.ndim != 1 or result.shape[0] != row_count or result.dtype.kind != "b":
        raise ResearchDSLValidationError(f"{label} expression must produce one boolean per input row")
    return np.asarray(result, dtype=np.bool_)


def evaluate_strategy_dsl(program: Any, raw_columns: Any) -> dict[str, Any]:
    """Evaluate a validated strategy DSL over an explicit finite numeric snapshot."""
    canonical_program = validate_program(program)
    if not isinstance(raw_columns, dict) or not raw_columns or len(raw_columns) > MAX_COLUMNS:
        raise ResearchDSLValidationError(f"columns must be a non-empty object with at most {MAX_COLUMNS} fields")
    unknown = set(raw_columns) - set(FEATURE_REGISTRY)
    if unknown:
        raise ResearchDSLValidationError(f"columns are outside the pinned feature registry: {sorted(unknown)}")
    required: set[str] = set()
    required |= _validate_node(canonical_program["entry"], depth=0, counter=[0])
    required |= _validate_node(canonical_program["exit"], depth=0, counter=[0])
    missing = required - set(raw_columns)
    if missing:
        raise ResearchDSLValidationError(f"required feature columns are missing: {sorted(missing)}")
    columns: dict[str, np.ndarray] = {}
    row_count: int | None = None
    for name, values in raw_columns.items():
        try:
            array = np.asarray(values)
        except (TypeError, ValueError) as exc:
            raise ResearchDSLValidationError(f"feature {name} is not a numeric series") from exc
        if array.ndim != 1 or array.dtype.kind not in "fiu":
            raise ResearchDSLValidationError(f"feature {name} must be a one-dimensional numeric series")
        if array.size < 1 or array.size > MAX_OBSERVATIONS:
            raise ResearchDSLValidationError(f"feature {name} length must be in [1, {MAX_OBSERVATIONS}]")
        if row_count is not None and array.size != row_count:
            raise ResearchDSLValidationError("all feature columns must have the same row count")
        if not np.isfinite(array).all():
            raise ResearchDSLValidationError(f"feature {name} contains missing or non-finite values")
        row_count = int(array.size)
        columns[name] = array.astype(np.float64, copy=False)
    if row_count is None:
        raise ResearchDSLValidationError("no feature rows were supplied")
    entry = _signal_mask(canonical_program["entry"], columns, row_count, "entry")
    exit_signal = _signal_mask(canonical_program["exit"], columns, row_count, "exit")
    return {
        "strategy_id": canonical_program["strategy_id"],
        "program_sha256": canonical_program["program_sha256"],
        "evaluation_contract_sha256": canonical_program["evaluation_contract_sha256"],
        "row_count": row_count,
        "entry_mask": entry,
        "exit_mask": exit_signal,
        "entry_mask_sha256": hashlib.sha256(entry.tobytes(order="C")).hexdigest(),
        "exit_mask_sha256": hashlib.sha256(exit_signal.tobytes(order="C")).hexdigest(),
        "execution_allowed": False,
        "market_access": False,
        "pnl_computed": False,
    }
