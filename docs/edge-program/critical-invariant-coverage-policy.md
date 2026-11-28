# Critical financial-invariant coverage policy

The Ubuntu and Windows CI jobs enforce line-coverage floors for modules that decide expected
net alpha, allocate risk, maintain the order journal, or gate paper execution. The thresholds
are stored in `scripts/validate_critical_coverage.py`; the verifier fails when a required XML
entry is missing, malformed, or below its floor. A package-wide average cannot hide an
untested order or risk module.

| Module | Minimum line coverage |
| --- | ---: |
| `decisions/net_alpha.py` | 90% |
| `evaluation/champion.py` | 85% |
| `evaluation/prospective.py` | 80% |
| `execution/oms/engine.py` | 70% |
| `execution/oms/evidence.py` | 80% |
| `execution/oms/journal.py` | 90% |
| `execution/oms/killswitch.py` | 85% |
| `execution/oms/oco.py` | 85% |
| `execution/oms/risk_gate.py` | 80% |
| `execution/oms/shortfall.py` | 70% |
| `risk/allocator.py` | 85% |
| `risk/exposure.py` | 85% |
| `risk/killswitch.py` | 90% |
| `risk/limits.py` | 80% |
| `risk/sizing.py` | 85% |
| `risk/stress.py` | 80% |

The floors are regression controls, not evidence of strategy profitability or correctness by
themselves. Tests must still assert cash, fills, risk limits, stale-data handling, and failure
behavior. CI retains the per-platform coverage XML so the exact module measurements can be
audited. This policy does not treat optional transport interfaces or broad presentation code
as financial-invariant modules.
