# Options writing and physical-settlement safety boundary

The current paper planners emit long-premium BUY plans or defined-risk debit spreads. They do not emit uncovered option-writing or executable physical-settlement instructions. Unverified broker margin and expiry settlement remain `NOT_VERIFIED`; physical delivery/assignment is emitted only as a hashed `SCENARIO_ONLY` report. The shared build policy denies every physical broker order before transport.

The focused suite covers planner side, option identity, risk and spread reports, expiry/assignment scenario labeling, and hostile OMS write refusal. This is a fail-closed boundary for the current paper-only phase. It is not evidence that broker margin, assignment processing, or real settlement has been operationally validated.

Evidence: `src/financial_brain/paper/options_plan.py`; `src/financial_brain/paper/options_spread.py`; `src/financial_brain/forward_edge/options_spread.py`; `src/financial_brain/forward_edge/options_risk.py`; `src/financial_brain/execution/order_policy.py`; relevant paper-options, forward-options, Four-Node and OMS tests.
