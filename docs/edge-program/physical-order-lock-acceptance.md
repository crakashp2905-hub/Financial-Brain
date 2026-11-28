# Physical-order lock acceptance

The repository's current paper-only phase does not permit physical broker orders. `execution/order_policy.py` is the shared denial policy, and the legacy Kite transport denies every non-GET request before credentials or network transport are used. Forward-edge cash mode resolves through the same denial boundary.

## Verification

The focused checks cover the shared lock with all legacy rollout locks open, static uniqueness of the physical-order path, and forged live flags supplied to forward paper and intraday paper/replay runners. The integration tests assert that no broker transport call occurs.

Run the broader relevant suites with:

```text
python -m pytest tests/test_product_charter.py tests/test_forward_edge_f00.py tests/test_launch_gates.py tests/test_evidence_labels.py tests/test_checklist_audit_export.py -q
```

The hashed phase acceptance record is `PA-18-07-physical-order-lock-acceptance-2026-11-27.json`. This verifies repository code paths for the stated phase; it does not attest external broker account settings.
