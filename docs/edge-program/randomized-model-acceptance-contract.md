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
