# Chronological linear forecasting baselines v1

`walk_forward_baseline_predictions` evaluates linear regression, ridge regression, and binary
logistic direction baselines on explicitly timestamped `ForecastSample` records. It requires
unique chronological decision times, finite comparably shaped features, and label availability
timestamps no earlier than feature decisions. Each fold uses only prior observations whose
labels matured before the first test decision; an optional bar embargo further separates
training and test. `StandardScaler` is fit inside each model pipeline on training rows only.

Each prediction carries its training-row count, training-manifest hash, actual return, forecast
outputs, and frozen parameter hash. This is a forecasting baseline component, not evidence of
predictive advantage or tradability. The model inputs, asset/horizon cohorts, and reports still
need to be wired into the common production walk-forward evaluation pipeline.

`tune_tree_forecast_baseline` adds a fixed maximum four-configuration histogram gradient
boosting search. It selects only on an earlier chronological validation block, purges labels
that have not matured at each boundary, then refits on matured pre-test rows. Test labels do not
select parameters. The selected parameters, validation scores, train IDs, and train/tuning
manifests are hashed; test outcomes remain separate report fields.
