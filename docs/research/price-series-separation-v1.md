# Raw, split-adjusted and total-return price tracks v1

The curated repo stores exchange close facts in `universe_snapshots.close_price`, exposes `adjusted_prices.close_raw` and `close_adj`, and stores index total-return data separately in `index_total_return`. The existing share-level `close_adj` combines split/bonus and cash-dividend adjustment factors and back-adjusts history using actions known today; it is not a raw close and should not be labeled as an independently observed quote.

`reconcile_price_series` adds a pure arithmetic contract that returns four separately named outputs: raw close, split/bonus-adjusted close, a dividend-inclusive total-return index rebased to 100, and a total-return price rebased to the first raw close. On each ex-date, the split-adjusted return is `close_t × shares_per_old_share / close_(t-1) - 1`; total return adds the declared cash dividend per post-action share before applying the same share multiplier. Split-only and dividend-only examples reconcile to zero economic return under the corresponding mechanical ex-date price change.

## Limits

The calculator consumes only supplied raw closes/actions and does not replace or migrate the DuckDB price tables. Its coverage label means every supplied input was reconciled, not that the market archive has complete actions. Rights issues, mergers, spin-offs, taxes, withholding, reinvestment timing and action revisions are not modeled. The production share-level `close_adj` still combines split and dividend factors; consumers need explicit integration before treating this calculator's separate tracks as canonical portfolio or research inputs. Existing adjusted history also uses future corporate-action knowledge, so historical point-in-time feature availability needs its own contract.
