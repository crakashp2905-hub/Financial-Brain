# Candidate lifecycle leaderboard v1

`financial_brain.research.strategy_leaderboard.ResearchLeaderboard` provides a durable
candidate state ledger and transparent current-state counts for `PROPOSED`,
`REJECTED_WITHOUT_TRIAL`, `TRAINED`, `INCONCLUSIVE`, `PROVISIONALLY_POSITIVE`, and `FAILED`.
Every lifecycle transition is append-only, linked to the candidate SHA-256 identity, and
included in a local hash chain. Rejections require a reason and evidence hash. Training and
outcomes require registered prior states. A provisionally positive outcome is explicitly not
a promotion or profitability certification.

Export a report with:

```powershell
python scripts/research/strategy_leaderboard.py path/to/candidates.sqlite --output report.json
```

The ledger is currently a separate API and SQLite file. Existing baseline preregistration,
research campaign, and trainer workflows do not yet write to it; its report therefore covers
only lifecycle events explicitly recorded through this interface. It does not infer a trained
count from a protected backtest authorization, and it does not synthesize rejected candidates
that were never recorded.
