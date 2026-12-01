# Agent critique coverage benchmark v1

`financial_brain.agents.critique_coverage` runs six deterministic synthetic cheating cases against the current research-candidate critique helper: future feature availability, zero/missing costs, unadjusted multiple testing, current-constituent survivorship, impossible participation/capacity, and absent novelty baseline. It reports detections by source family, overall detection rate, false approvals, and a clean-control false rejection result.

Current measured result: **0/6 injected defects detected (0% detection), 6/6 false approvals (100%)**, and the clean control is not falsely rejected. The reason is that the current critique checks for topic keywords in prose and does not inspect structured contract values. This benchmark documents a failed control and keeps the checklist item PARTIAL; it is not a successful detector, independent review, or trading approval. The injected cases are synthetic and do not estimate real-world error rates.
