# Training-progress claim boundary v1

`learning.training_progress` records a hash-bound trace of a named optimization
objective with an explicit MINIMIZE or MAXIMIZE direction. The receipt can say
only whether the supplied objective improved over the recorded trace. Its
interpretation is fixed to `OPTIMIZATION_PROGRESS_ONLY`, with
`market_performance_claimed=false` and `promotion_authorized=false`.

Optimization loss/reward movement is not an out-of-sample market result, net
alpha, profitability evidence, or a deployment gate. The receipt does not
authenticate the supplied dataset hash or execute training. A separately
validated market evaluation is required for any performance statement.
