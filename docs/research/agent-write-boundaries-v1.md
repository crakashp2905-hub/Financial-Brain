# Agent write boundaries v1

The `agents.permissions` module defines fail-closed write domains for learning state, research evidence, paper portfolio state, and release policy. The learning lifecycle checks the learning-state domain on every trial/event write. The policy registry checks the research-evidence domain on candidate and evidence-state writes; its own transition rules require a human reviewer and receipt for `REVIEW_ELIGIBLE`.

Research agents, hypothesis generators, experiment executors, and evaluators cannot request the paper-portfolio or release-policy domains through this guard. Paper operators may update their paper portfolio and emit lifecycle evidence, but cannot change release policy. Unknown actor/domain combinations are denied.

## Limitations

This is an application-level guard, not an operating-system security boundary. Existing paper cash, fill, inventory, and balance stores do not yet invoke this authorization check, and agents are not yet launched in restricted worker processes. Consequently this does not prove that arbitrary in-process research code cannot open a portfolio database directly. SL-03-04 remains PARTIAL until portfolio write adapters enforce the guard and the research runtime is separated from accounting and release-policy credentials/paths.

## Verification

`tests/test_agent_permissions.py`, `tests/test_learning_lifecycle.py`, and `tests/test_learning_policy_registry.py` cover the deny-by-default role matrix and the guarded write paths. Ruff and mypy pass.
