# Paper session operational authorization

`PaperOperationalPlan` is a frozen, exact-scope operational contract separate from strategy validation and performance scores. It binds a strategy code digest, capital-source identity and evidence digest, available and allocated INR, per-trade/daily/drawdown loss ceilings, freeze/session times, and an emergency runbook identity and digest. The required emergency sequence is to disable new entries, cancel working orders, reconcile positions, and require human review of exits.

`authorize_paper_session` accepts only a valid, signed `PAPER_SESSION_OPERATIONS` receipt from `ApprovalReceiptStore` for the exact plan digest. The signature must be valid during the session and remain valid through session end. The plan must be frozen before its session, capital evidence must have been available by freeze time and remain fresh through session end, and requests outside the session fail closed. Risk bounds must satisfy per-trade loss <= daily loss <= drawdown <= allocated capital <= sourced available capital.

This is a paper session authorization receipt, not a strategy quality decision, order ticket, or broker permission. It emits no order and cannot enable physical execution. A validation score is not an input to or substitute for this operational approval. `ForwardSessionRunner` requires the receipt before opening `LIVE_PAPER`, records the signed scope in durable preflight evidence, revalidates it on restart, and checks its in-process authorization latch before recording a new trade decision or creating a paper entry. Legacy `paper-intraday` live mode also requires the exact signed plan before creating its ledger or polling quotes, revalidates at market open, applies plan capital and loss caps, and disables new entries at the approved session end while continuing to manage exits. Prospective option intents written through `options_forward.record_intent` require a per-intent signed plan, record its authorization proof, reserve loss budgets across overlapping intents from the same paper capital source, and reject observed entry premium above the signed per-trade cap. Monitoring/ingestion and position-close decisions remain available without a new-entry authorization, so safe exit handling is not blocked.

The legacy CLI accepts `--operational-plan-file`, `--operational-approval-db`, and `--operational-actor-keys-file`; trusted keys are a JSON map from human actor ID to base64-encoded 32-byte Ed25519 public key. The legacy approval is bound to its source/config digest, exact NSE universe, strategy implementation, data permission, cohort, and the 09:15–15:30 IST session. A missing or mismatched plan/receipt/key blocks before ledger creation and quote requests.

## Current limitations

- The gate covers forward `LIVE_PAPER` start/restart and entry creation, legacy `paper-intraday` live sessions, and prospective option intents written through `options_forward`. The separate derivatives-subledger package/fill API and any other option admission paths remain unbound.
- The capital source digest and emergency runbook digest are bound to the owner's signature but the gate does not independently retrieve or authenticate those underlying documents.
- Emergency actions are declared and hashed, not automatically executed. A human still reviews exit actions; automated exit safety is unproven.
- Trusted actor key enrollment/rotation and identity-provider assurance remain deployment responsibilities.
- No physical broker orders or real-money activity are enabled or tested.

Evidence: `src/financial_brain/forward_edge/operational_authorization.py`; `src/financial_brain/forward_edge/approvals.py::ApprovalReceiptStore`; `tests/test_operational_authorization.py`.
