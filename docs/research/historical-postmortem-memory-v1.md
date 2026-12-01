# Historical failure postmortem memory v1

`import_failed_trial_ledger()` imports explicit `verdict=FAIL` JSONL rows into the existing append-only research failure memory. The importer preserves the full frozen source-row content, source-line SHA-256, whole-ledger SHA-256, source line, failed gate codes, and recorded time. Repeated import of the same unchanged ledger is idempotent; malformed rows or conflicting IDs fail closed.

The trial ledger is summary evidence. Its generated family/variant identity is a pointer to one historical trial row, not a behavior-complete strategy variant. Every imported row is `SUMMARY_ONLY` and cannot affect the exact-variant repeat penalty. This avoids turning old aggregate results into a veto against new research.

The committed ledger currently contains 13 failed trial rows, including B4 index mean-reversion/VWAP and other named families. A separate Four-Node study records all 128 tested interpretations in `docs/strategies/four_node/results/README.md` and `grid.json`; its failure-memory importer retains that study's own contamination limitations. No clear source-backed postmortem labelled “indicator-only intraday” was found, so that checklist gap remains open.
