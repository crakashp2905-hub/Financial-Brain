from __future__ import annotations

import ast
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_EXTERNAL_ALGORITHM_PACKAGES = {
    "d3rlpy", "stable_baselines3", "sb3_contrib", "tianshou", "cleanrl", "skrl",
}


def test_learning_algorithm_modules_do_not_delegate_to_external_rl_packages():
    learning_root = ROOT / "src" / "financial_brain" / "learning"
    imported_roots: set[str] = set()
    for source in learning_root.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(alias.name.split(".", maxsplit=1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", maxsplit=1)[0])
    assert not imported_roots & FORBIDDEN_EXTERNAL_ALGORITHM_PACKAGES


def test_pytorch_is_optional_infrastructure_not_a_core_algorithm_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    core_requirements = [str(requirement).lower() for requirement in project["dependencies"]]
    optional = project["optional-dependencies"]
    assert not any(requirement.startswith("torch") for requirement in core_requirements)
    assert any(any(str(requirement).lower().startswith("torch") for requirement in requirements)
               for requirements in optional.values())


def test_in_house_tabular_iql_source_is_present_and_uses_local_math_implementation():
    implementation = ROOT / "src" / "financial_brain" / "learning" / "iql.py"
    source = implementation.read_text(encoding="utf-8")
    assert "def fit_tabular_iql" in source
    assert "def _expectile" in source
    assert "d3rlpy" not in source and "stable_baselines" not in source
