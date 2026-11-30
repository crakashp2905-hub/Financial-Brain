# Candidate break-even execution cost v1

The break-even gate starts from a candidate's frozen expected gross alpha and desired minimum net alpha. It deducts declared fixed broker fees, statutory charges, and borrow/carry to compute the maximum tolerable round-trip spread, slippage, and market-impact cost in basis points. It also reports the remaining break-even fixed-fee budget after measured variable costs and converts all-in cost/expected net alpha to INR at the requested notional.

Observed costs count only when they match instrument, notional band, participation ceiling, quote receipt latency, and the frozen evidence cutoff. At least 30 eligible observations are required by default. If the P90 observed execution cost exceeds the derived ceiling, status is `EXECUTION_UNATTAINABLE`; a non-positive execution budget is immediately unattainable; insufficient matched evidence is `INCONCLUSIVE`. This provides a concrete cost-per-trade rejection check instead of relying on gross signal strength.

Observation manifest, gross-alpha evidence, and cost-model hashes are recorded. Historical samples are allowed before the cutoff; future or late-received quotes cannot enter. The report does not establish future alpha or guarantee fills.

Run `pytest -q tests/test_strategy_break_even.py` to verify break-even arithmetic, INR conversion, matched-size costs, insufficient evidence, impossible budgets, and future-data rejection.
