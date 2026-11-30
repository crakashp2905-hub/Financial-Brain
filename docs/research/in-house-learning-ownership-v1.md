# In-house learning implementation ownership v1

Financial Brain's learning algorithms are implemented in the repository's own
`financial_brain.learning` modules. The tabular IQL reference and Bellman/CQL
screen are local Python implementations; tests guard against importing common
third-party RL algorithm packages from the learning package. PyTorch remains an
optional infrastructure dependency for separate neural workloads and is not a
core dependency or an outsourced market-signal model.

This ownership boundary does not mean the full offline-RL algorithm suite is
complete. Trained CQL, production IQL, continuous-control methods, common-data
comparisons, and market validation are still open checklist work. The ownership
test enforces package/dependency boundaries, not algorithmic correctness or
profitability.
