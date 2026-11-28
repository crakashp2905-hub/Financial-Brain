# Unified checklist v3.0 audit export

`v3.0-audit.jsonl` is the deterministic, one-record-per-source-item audit view of the authoritative v3.0 checklist. It contains all 1,378 checklist IDs, including `UNASSESSED` rows; source Markdown line and text; current status; recorded tests; acceptance-artifact hash; blocker; commit; and linked evidence. Blank or null evidence remains explicit and is not inferred as completion.

Regenerate the export after changing the canonical ledger with:

```text
python scripts/export_checklist_audit.py
```

Verify source IDs, item text, canonical counts, assessed-item list, and checked-in bytes with:

```text
python scripts/export_checklist_audit.py --check
python -m pytest tests/test_checklist_audit_export.py -q
```

CI runs the freshness check. `scripts/checklist_completion_gate.py` separately audits each `COMPLETE` row for an existing documentation reference, a test record and test file, and a SHA-256-matching acceptance artifact.
