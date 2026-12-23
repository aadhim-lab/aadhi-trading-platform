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
response shapes. It has not yet been run against the live exchange, because the build
environment cannot reach it. Do that check on the server before switching it on.

Not built: order book depth, the websocket stream (quotes are polled), and refreshing tick
and lot sizes from the exchange's market details. The six seeded markets carry indicative
tick and lot sizes; nothing trades on them.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
