# coindcx adapter

Crypto prices from public endpoints, for our own testers only until written permission exists to show them to others. Prices only: this adapter has no order, account or key handling.

| | |
|---|---|
| Work package | WP-06 |
| Kind | `MARKET_DATA` |
| Interface | `aadhi_sdk.adapters.MarketDataAdapter`, implemented by `CoinDCXFeed` |
| Venue | `COINDCX` |
| Data source | `EXCHANGE_PUBLIC_INTERNAL` |

## What it does

- **Quotes** from the public ticker. One call serves every symbol and is reused for two
  seconds, so many requests from us become one request to the exchange.
- **Candles** (1m, 5m, 15m, 1h, 1d) from the public candle history, oldest first, page by
  page. A candle that is still forming is never returned.
  The exchange refuses its own 5m interval (status 422 in the live check of 2026-12-24),
  so 5m candles are built here from its 1m candles and it is never asked for 5m.
- **Exact numbers.** Prices and volumes are read from the response text as `Decimal`.
- **Failure handling.** A timeout, an error status, a redirect, an oversized or malformed
  answer raises `FeedUnavailable`. The adapter then waits before calling again: 2 seconds,
  doubling to 2 minutes, or as long as the exchange asks when it answers 429 (at most 10
  minutes). Error text from the exchange is never passed on.
- **Checks on what comes back.** A quote needs a positive last price and a timestamp. A
  missing or zero bid or ask is left empty. A candle whose high, low, open and close do not
  agree is dropped.

## What it must never do

- No order, account, balance, wallet or withdrawal call. It only sends `GET` to three
  public addresses, with no key and no credentials. A test checks every request it makes.
- Its prices are for internal testing. CoinDCX's terms do not allow market data to be
  redistributed or displayed to others. The data service serves them only to a caller
  holding the scope `marketdata:exchange-internal`, and the feed is off unless
  `AADHI_DATA_COINDCX_ENABLED=true` (decision record 0015).

## Status

Built against the published API documentation, with tests that use the documented
response shapes. The build environment cannot reach the exchange, so the check against the
live exchange is a command to run on the server before the feed is switched on, and again
whenever the exchange changes its API:

```
python -m aadhi_adapter_coindcx.check
```

It makes about ten public `GET` requests two seconds apart, with no key, prints one JSON
report and exits 0 when every check passed. The report holds counts, ages and pass or fail,
and no prices, so it can be pasted into a ticket. With `--history` it reports instead how
far back the daily candles of each seeded market go: first day, last day, days and gaps.

Terms, read again on 24 December 2026 (the terms section of the exchange's API
documentation): use is free and licensed to the user; market data, and charts or analytics
derived from it, may not be redistributed, displayed or disseminated to third parties. So
these prices, and results worked out from them, are for the owner's own account only.

Not built: order book depth, the websocket stream (quotes are polled), and refreshing tick
and lot sizes from the exchange's market details. The six seeded markets carry indicative
tick and lot sizes; nothing trades on them.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
