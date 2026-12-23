# 0012. Market data sources and the synthetic market

Status: Accepted, 23 December 2026

## Context

The beta trades in simulation only, and no market-data licence exists yet. Exchange terms
(NSE and BSE, CoinDCX, Coinbase, Binance) do not allow their prices to be shown to other
people without one. Backtests must be reproducible (AT-04), a broken feed must be caught
and marked (AT-03), and a user's imported Zerodha trades must map to real instruments.

## Decision

- **Three kinds of instrument, told apart by `data_source`.**
  - Venue `SIM`, `SYNTHETIC`: fictional instruments (`SIMBANK`, `BTCINR` on `SIM`, and so
    on) priced by a generator. Paper trading, bots and backtests run on these.
  - Venues `NSE` and `BSE`, `USER_HISTORY`: reference records used to map imported trades.
    The data service serves **no price** for them: a quote has no bid, ask or last and is
    marked stale. A real symbol never shows a generated or borrowed number.
  - Exchange venues added by price adapters, `EXCHANGE_PUBLIC_INTERNAL`: visible only to a
    caller holding the scope `marketdata:exchange-internal`, which the control service
    grants to our own testers and internal services. Everyone else gets 404.
  - `LICENSED` is served to nobody until a licence is on file and a later record says so.
- **The generator is a pure function** of (generator version, seed, instrument, time). It
  uses SHAKE-256 for randomness and integer and `Decimal` arithmetic only, so prices are the
  same on every machine. Wider candles are built from one-minute bars. It never returns
  anything later than the current time. A golden test pins its output; a change that would
  move a price must raise `GENERATOR_VERSION`.
- **Instrument IDs in the seed file are fixed.** They were issued once by
  `aadhi_sdk.ids.new_id` and are committed in `services/data/src/aadhi_data/seed/`, so every
  service and test refers to an instrument by the same ID. New records get a new ID from
  `new_id`; an existing ID is never changed or reused.
- **Every quote passes the quality monitor before it is served or published.** A quote that
  is out of order, crossed, impossible or an unconfirmed jump is quarantined. The last good
  quote is served with `stale: true` once it is older than its source's limit.
- **The data service keeps no database tables in the beta.** Its state is the seed file, the
  generator and the last good quote per instrument in memory. Raw-payload retention and a
  time-series store arrive with the first licensed feed.

## Consequences

- Results on `SIM` instruments are simulations on made-up prices. They are not evidence
  about any real market and are never presented as such.
- The synthetic market has weekly regimes and a weak pull towards each instrument's base
  price. A strategy can fit those; that says nothing about real markets.
- Imports of symbols that are not in the seed go to mapping review until the reference list
  grows (a licensed or broker-supplied instrument list).
- `XSIM` is a calendar of its own (Indian cash hours, every weekday, no holidays), so adding
  real holidays to `XNSE` never changes synthetic history.
