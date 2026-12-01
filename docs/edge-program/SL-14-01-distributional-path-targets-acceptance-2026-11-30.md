# SL-14-01 distributional portfolio path targets

## Target contract

`portfolio_episodes_from_risk_report` extracts chronological net-return episodes from the content-hash-verified long-horizon runner report. Every target episode is bound to its persisted paper-session close SHA-256; the source report also carries benchmark and cash-return identities/hashes and the point-in-time cash-weight basis.

`build_distributional_path_targets` compounds adjacent after-cost sessions into explicitly named 1/5/20-session (or caller-selected) paths. For each horizon it emits empirical quantile return targets, downside CVaR, the predeclared catastrophic-loss threshold, catastrophic path count/rate, and the source hashes for every catastrophic path. Missing source hashes, invalid dates, unordered data, uncovered horizons, malformed quantile levels, and non-finite compounded paths are rejected. It records INSUFFICIENT until the minimum path count is met and warns that overlapping windows are dependent.

These are replayable research targets for distributional learners; they do not train a critic, claim independent observations, generalize beyond the observed market regime, or authorize policy changes. The existing quantile Bellman target and quantile-Huber loss remain available for later training integration.

## Verification

- `python -m pytest tests/test_learning_risk_distribution.py tests/test_forward_edge_runner_risk_report.py tests/test_forward_edge_performance_report.py tests/test_forward_edge_trader_dashboard.py -q`: 32 passed.
- The real SQLite-backed runner/report/dashboard test also extracts source-bound portfolio episodes and produces distributional path targets.
- Negative cases reject unbound source data, tampered report hashes, missing session coverage, late market evidence, and unsupported horizons.
- Ruff, mypy, and `git diff --check` pass on all changed modules.

## Limitations

The repository contains no user-generated long market history or live paper P&L from which to claim a profitable distribution. A generated path report remains evidence-labeled and history-gated. Regime labels default to UNKNOWN unless separately sourced; the target report makes no independence or regime-adjustment claim.
