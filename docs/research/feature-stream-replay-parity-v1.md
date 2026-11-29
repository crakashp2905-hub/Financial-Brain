# Feature stream/replay parity v1

The index 15-minute feature parity fixture compares two views of identical market
events at each decision boundary: forward processing receives only the minute-event
prefix available then, while historical replay receives the full session history and
must produce the same features after applying the same decision clock. It exercises
four completed prefixes (30, 45, 60, and 75 minutes) and compares every emitted feature
within an absolute tolerance of `1e-12`.

The fixture uses the production `build_15m_bars` and `features_at` functions. It records
the current replay/forward mathematical contract and prevents complete future rows from
changing an earlier decision's feature vector.

## Limits

This is an index-forecast fixture, not proof that all strategy and feature families use
the same production stream/replay path. The repository still needs a shared production
feature service, end-to-end `ForwardSessionRunner` and offline replay integration, quote
and correction-event parity, and golden fixtures from authorized captured market data.
No trading-edge or profitability claim follows from numerical parity.
