# Agent runtime budget v1

`ResearchRuntimeLimits` declares CPU seconds, GPU seconds, wall seconds, scratch-disk bytes, and trial count. `ResearchRuntimeBudget` measures process CPU and monotonic wall time, checks scratch-directory file sizes, accepts cumulative GPU duration from the trusted worker, and raises a stable exhaustion code. It permanently halts after exhaustion. The fixture-only research `Campaign` checks the guard before each action and starts/counts a trial before every fixture backtest; exhaustion is journaled and denies subsequent actions.

## Integration and measurement limits

The current campaign can stop at cooperative action/trial boundaries; it cannot preempt an already-running arbitrary task. GPU duration must be reported by a trusted worker and is not collected from a device driver here. The broader experiment executor and container/process supervisor are not yet wired to these limits. SL-03-09 remains PARTIAL until those runtime enforcement paths and telemetry are connected.
