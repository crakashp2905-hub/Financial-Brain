# Four-Node research strategy: implementation and validation contract

This note records the archived XAU reference and the current India-oriented research implementation. A passing software test is not a claim of a profitable edge or live-readiness.

## Frozen source and unsupported XAU validation — FB-2501/2535

The user-supplied XAUUSD M1 rules and archived Pine reference are preserved verbatim under `docs/strategies/four_node/source/` with checksums. `FourNode_XAU_Original_v1` retains source units but is not executable as a validated strategy. This checkout has no permission-cleared XAU historical dataset, so no XAU backtest or performance claim is made. The India variant is separate and remains gated by unresolved owner choices.

## Wilder indicators and daily Fibonacci anchors — FB-2509/11

SMMA uses Wilder recurrence with an n-observation SMA seed; values remain unavailable through warm-up, missing values reset the seed, and session reset versus continuous smoothing is an explicit policy. The 20-period Low, Close (`20C`), and High bands are separate. Close bands include periods 8, 50, 100, and 200. Daily Fibonacci snapshots use the full versioned source ratio set, explicit anchor direction, completed-session data, source/evaluation clocks, and reject future/incomplete anchors.

## Confirmed pivots and N1-N4 state — FB-2512/14

Pivot detection configures left/right confirmation windows, strict/leftmost/rightmost plateau policy, minimum swing, and alternating sides. A pivot is actionable only after right-side confirmation; future bars do not revise previously emitted confirmed events. The N1-N4 stream state machine defines same-side replacement, session reset/invalidation, expiry, same-bar conflicts, immutable event IDs, idempotent duplicate replay, and conflicting-payload rejection.

## Pattern filters, barriers, exits and sizing — FB-2518/26

D1 and D2 distance limits have independent configurable boundary policies. Barriers distinguish levels ahead of entry from levels behind it; only relevant ahead barriers can reject the setup. Initial stops are placed beyond N3 on the correct side and rounded outward to exchange ticks. Trailing logic removes the fixed target at its configured favorable-move threshold and ratchets without loosening; quote-based long exits use bid and short covers use ask. Sizing uses rupee capital-at-risk, stop distance, contract multiplier, spread/slippage and whole-lot constraints; the XAU forex balance multiplier is not applied to Indian options.

## Point-in-time replay and architecture reuse — FB-2533/34

The README reuse map compares repository pivots, indicators, Kite minute ingestion, option candidate/replay modules, and exit plans with Four-Node additions and remaining integration gaps. Reuse of a component does not imply a complete signal-to-order path. Replay retains source and availability timestamps, hashes bars, applies historical eligibility and warm-up, confirms pivots after right-side delay, and compares stream and replay over identical observed prefixes. Revised full-history ZigZag output is not used as trading evidence.

## Adversarial scope and empirical limitations — FB-2543

Focused adversarial fixtures cover repainting, missing/irregular bars, duplicate IDs, session/holiday boundaries, same-bar ambiguity, bid/ask constraints, expiry, crash recovery and order isolation. The exploratory 128-variant India grid is not independent validation: the recorded TEST period overlaps 2024+ data and source NPZ inputs are absent. Recorded discovery/validation results do not establish positive after-cost performance; no variant is promoted.

Evidence: `docs/strategies/four_node/README.md`, its source checksums and results disclosure, `src/financial_brain/strategies/four_node/`, and the item-specific test-backed acceptance records.
