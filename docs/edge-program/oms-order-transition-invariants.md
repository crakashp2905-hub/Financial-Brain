# OMS order transition invariants

The OMS order model is an immutable state machine. `execution/oms/model.py`
allows only declared transitions and preserves client identity, strategy, session,
instrument, side, quantity, limit price, product, and parent linkage across a
transition. Fill quantity must be a whole number within the original order size,
must not decrease, and must match the FILLED/PARTIAL state. Limit, arrival, and
average fill prices must be finite and positive; boolean values are not accepted
as quantities or prices.

The transition helper permits changes only to broker identity, fill details,
reason, and metadata. This prevents callers from using an otherwise legal state
transition to rewrite the economic terms of an existing order. The journal
continues to make each accepted order state exactly-once and tamper-evident.

Focused acceptance tests in `tests/test_oms.py` cover invalid states, quantities,
prices, state/fill mismatches, illegal term mutation, monotone partial fills,
exactly-once journaling, and full/partial/cancelled order paths. `tests/test_forward_edge_order_journal.py`
and `tests/test_portfolio_durable_reservations.py` exercise journal and reservation
integration. These controls cover the legacy OMS order envelope; they do not
complete all-desk inventory reconciliation, options-leg transition validation,
or portfolio-wide capital accounting. PA-04-05 therefore remains PARTIAL.
