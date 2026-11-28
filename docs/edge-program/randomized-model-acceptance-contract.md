# Randomized model acceptance contract

## PA-17-12 — forecast calibration and trade expectancy

Forecast calibration is evaluated on a strictly later matured holdout using
frozen predictions and Brier/log loss/reliability bins. Economic expectancy is
computed separately from complete trade outcomes with itemized costs. A calibrated
forecast is not treated as proof of positive net expectancy or execution
authorization; missing or incomplete-cost outcomes cannot be promoted as profitable.

Evidence: `src/financial_brain/kernel/probability_calibration.py`;
`src/financial_brain/forward_edge/trade_expectancy.py`;
`tests/test_kernel_probability_calibration.py`;
`tests/test_forward_edge_trade_expectancy.py`.


## PA-17-13 — promotion leakage and custody denial

Promotion acceptance requires an exact inference plan registered before the
research look and bound to the approved dataset, method, and lags. Outcomes
available by prediction time cannot be reused as a matured holdout. Candidate
looks omitted from the registered family and retrospective registrations are
rejected. Local paper mode cannot be relabeled as independent custody by a caller.

Evidence: `tests/test_kernel_probability_calibration.py`;
`tests/test_forward_edge_f08.py`; `tests/test_evidence_labels.py`;
`src/financial_brain/research/inference_registration.py`;
`src/financial_brain/forward_edge/evidence_labels.py`.
