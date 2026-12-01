# Strategy matched controls v1

`compare_strategy_controls` requires exactly four frozen controls on the candidate's identical observation dates: a random book, time-shifted signal, sector-neutral control, and equal-turnover control. All candidate and control rows reconcile net return as gross return less non-negative costs. Every control is compared using paired net excess returns and a Newey-West interval; the suite passes only if every control is exceeded.

The random-book control requires at least 200 null draws, the same eligible-universe manifest, the same number of names, the same measured turnover, and a candidate statistic that beats the empirical 95th percentile. The time-shift control requires a positive frozen bar shift. The sector-neutral control binds a point-in-time sector-map hash. The equal-turnover control enforces matching observed turnover. All runs must share exactly the candidate's chronological periods.

The report binds candidate and control return rows, data manifests, generation protocols, null draws, and control metadata into a reproducible evidence hash. `INCONCLUSIVE` is used when the sample floor is not met or the interval overlaps zero. A pass is comparative evidence only; it does not establish profitability or authorize execution.

Run `pytest -q tests/test_strategy_controls.py` to verify matched coverage, null separation, cost arithmetic, turnover/size/universe constraints, period alignment, and hash verification.
