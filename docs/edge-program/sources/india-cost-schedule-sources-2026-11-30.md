# Indian retail trading cost schedule source snapshot

Captured for the Financial-Brain cost model on 2026-11-30. This is a curated source
snapshot for a retail Zerodha account trading NSE listed equity and equity derivatives.
The SHA-256 of this file is pinned by the effective-dated schedule factory. It does not
authenticate the external pages; the URLs and quoted rates below are the source lineage.

## Primary tax and exchange sources

- NSE investor levies page: <https://www.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies>
  - The page lists SEBI turnover fee as 0.0001% (₹10 per crore), GST as 18%, stamp duty
    as 0.015% delivery equity, 0.003% non-delivery equity, 0.002% equity futures and
    0.003% equity options.
  - Its STT table explicitly compares rates effective 2026-04-01 with rates through
    2026-03-31: delivery purchase/sale 0.1% each; non-delivery equity sale 0.025%;
    options sale 0.15% on premium (prior 0.10%); exercised option 0.15% on intrinsic
    value (prior 0.125%); futures sale 0.05% on traded price (prior 0.02%).
  - NSE page reports updated 2026-04-17.
- NSE Finance & Accounts circular NSE/FA/73061 dated 2026-02-27:
  <https://nsearchives.nseindia.com/content/circulars/FA73061.pdf>
  - Effective 2026-03-01, member outflow (transaction charges plus IPFT contribution)
    is ₹307/crore each side cash, ₹183/crore futures and ₹3,553/crore options premium.
  - It gives revised transaction charge / IPFT components respectively as ₹306.99/₹0.01,
    ₹182.99/₹0.01 and ₹3,552/₹0.01 per crore.

## Broker-specific components

- Zerodha current charges: <https://zerodha.com/charges/>
  - Equity delivery brokerage is zero. Intraday equity and futures brokerage is 0.03%
    or ₹20 per executed order, whichever is lower. Options brokerage is ₹20 per order.
  - Current NSE transaction charge totals displayed are 0.00307% cash, 0.00183% futures,
    and 0.03553% options premium.
  - SEBI charge is ₹10/crore; DP charge is ₹15.34 per scrip on delivery sale.
  - The page lists GST at 18% of brokerage, SEBI and transaction charges.
  - The page is dynamic and does not publish a complete dated historical broker tariff.

## Configuration boundaries

- The factory models sourced NSE charge schedules from 2023-03-24 onward, with a
  2026-03-01 exchange-fee boundary and a 2026-04-01 derivatives STT boundary.
- Broker rates are a current Zerodha snapshot; their historical effective dates are not
  claimed. Use broker contract notes for historical reconciliation.
- BSE categories, exercised-option intrinsic-value STT, physical-settlement brokerage,
  securities-level exceptions, and pre-2023 exchange tariff history are not fully
  represented by the present generic `CostModel` and remain explicit coverage gaps.
- Impact is a separately configured estimate, not an exchange or broker levy.
