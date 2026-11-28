# Mutual-fund paper-book lifecycle and evidence contract

This document records the repository's local mutual-fund paper-book behavior. It does not claim a live registrar, AMC, bank, exchange, or broker integration. External order acceptance, NAV publication, payment realization, and scheme-rule completeness require source-backed observations; simulated events remain labeled assumptions.

## Orders and share-class identity — FB-0701/02/03 and FB-1308

A scheme code alone does not identify a mutual-fund share class. The canonical identity preserves plan, option, and ISIN separately, so direct and regular plans of the same scheme remain distinct; effective-dated versions keep identity stable as of historical dates.


`MFOrder` is immutable and binds synthetic paper account/folio, scheme/plan/option, transaction kind, amount or units, request time, and a canonical digest. Order states distinguish REQUESTED, ACKNOWLEDGED, ACCEPTED, and REJECTED; effective acceptance time is separate from receipt time and platform validity comes from a source-bounded scheme business calendar. Purchase payments keep initiation, scheme credit, and funds-available timestamps separate; missing events remain missing and observed events require their own source evidence.

Evidence: `src/financial_brain/kernel/mf_order.py`; `src/financial_brain/paper/mf_order_book.py`; `src/financial_brain/kernel/mf_purchase_payment.py`.

## NAV returns and TER — FB-1314

Published NAV-ratio returns are labeled TER already reflected and cannot be reduced by TER again. TER may be used separately only for a forward gross-return projection; IDCW cash and reinvestment flows are independent.

Evidence: `src/financial_brain/research/mf_return_accounting.py`; `tests/test_mf_return_accounting.py`.

## Eligible NAV and allotment — FB-0705/06

Eligible purchase NAV date is derived from the accepted request, credit/utilization events, effective published cutoff, and sourced calendar. APIs do not accept a caller-chosen favorable historical NAV. Purchase remains durably NAV_PENDING without units until the eligible day's exact as-known NAV observation is available; fractional units, cash journal, FIFO lot, and replay identity are committed atomically.

Evidence: `src/financial_brain/kernel/mf_purchase_eligibility.py`; `src/financial_brain/paper/mf_purchase_book.py`; `tests/test_mf_purchase_eligibility.py`; `tests/test_mf_purchase_book.py`.

## Redemptions, charges, settlement, and switches — FB-0707/10

Redemption eligibility derives NAV date from accepted order/cutoff/calendar; lot selection is FIFO unless a source-backed platform rule specifies otherwise. Units are reserved against folio-specific open lots; exit loads and effective-dated transaction charges are applied from sourced scheme terms. Redemption value remains a receivable through VALUE_CONFIRMED and PAYOUT_PENDING, and becomes spendable only at CASH_AVAILABLE. Switch-out and switch-in are paired but asynchronous; the target purchase cannot redeploy proceeds before availability.

Evidence: `src/financial_brain/kernel/mf_redemption_eligibility.py`; `src/financial_brain/paper/mf_redemption_settlement.py`; `src/financial_brain/paper/mf_lot_book.py`; `src/financial_brain/paper/mf_switch_book.py`; `src/financial_brain/paper/mf_exit_loads.py`; `src/financial_brain/providers/mf_scheme_terms.py`.

## Systematic flows — FB-0711/12

Each SIP installment is an independent payment/allotment event; MISSED remains terminal and cannot be silently retried. SWP and STP are modeled as redemption plus payout/purchase legs with accepted-order cutoffs, source-known NAV, reserved cash or units, applicable charges, and cancellation/replay controls. Each event keeps its own evidence and clocks.

Evidence: `src/financial_brain/kernel/mf_sip.py`; `src/financial_brain/kernel/mf_systematic_flows.py`; `src/financial_brain/paper/mf_sip_book.py`; `src/financial_brain/paper/mf_systematic_flow_book.py`.

## Folios, valuation, and IDCW — FB-0713/15

Minimums, fractional units, partial redemption, restrictions, lock-ins, and NAV availability are checked against exact scheme/plan/option/ISIN/folio identity. Legacy folio ownership is not inferred. As-of valuation uses only NAV observations published/available by the report cutoff, reports last-known value with STALE or NAV_UNAVAILABLE status, and does not backfill later NAVs. IDCW cash and reinvestments post balanced, idempotent journal events; unit basis, cash remainder, splits, and mergers are preserved by lot.

Evidence: `src/financial_brain/paper/mf_folio_book.py`; `src/financial_brain/paper/mf_lot_book.py`; `src/financial_brain/paper/mf_flow_book.py`; `src/financial_brain/paper/terminal.py`.

## Assumed versus observed realization — FB-0717

The paper terminal reports settlement state, net payout, availability, realization basis, evidence reference, source identity, and hash. Pending proceeds are not called realized. Only CASH_AVAILABLE events with an explicit SIMULATED_ASSUMPTION or OBSERVED_EVIDENCE basis can be labeled realized; a simulated payout is never presented as independently observed.

Evidence: `src/financial_brain/paper/terminal.py`; `src/financial_brain/paper/mf_lot_book.py`; MF paper-book tests.

## Verification scope

The associated acceptance records point to the focused MF regression suite and per-item source/test hashes. Passing repository tests demonstrate the simulated ledger contract only. They do not verify external fund provider permissions, actual NAV delivery, bank settlement, or investment performance.
