# 0046. Simulated futures and options: contracts listed by rule, priced from the underlying

Status: Accepted, 24 December 2026

## Context

The owner asked for futures and options in simulation, at the platform's own generated
prices. Record 0033 refuses both, because margin, expiry, settlement, exercise and assignment
are not simulated, and a result from a model that leaves them out would be wrong.

This is built in parts that merge on their own: contracts and prices (this record), then the
ledger and costs, the simulated venue, risk, and only then the eligibility table, followed by
backtests and bots. Each part gets its own record where it changes a decision. Until the
table is changed, every futures and options order is still refused.

## Decision

1. **Contracts are listed by rule, not from a file.** `aadhi_data.derivatives` lists, for
   each family, one contract month expiring at the close of the last Thursday of the month,
   three months open at a time. Each month has one future, and calls and puts at 17 strikes
   around the underlying's price at the moment of listing. A contract appears in the master
   only once its listing time has passed, because its strikes come from a price of that
   moment and the generator knows its own future.
2. **One family for now**, on the simulated broad-market fund `SIMINDEXETF`: lot 500, tick
   0.05, strikes 5 apart, settled in cash against the underlying's close on the expiry day,
   options exercised only at expiry. These are the terms of a fictional exchange. They copy
   the shape of Indian index contracts and are not the terms of any real one.
   The underlying is a fund and not an index because the contract has no asset class for an
   index, and adding one is a breaking change to every client.
3. **Identifiers are derived.** `aadhi_sdk.ids.derived_id` gives the ID of a record that a
   rule creates: the UUIDv7 layout with the listing time and a hash of venue and symbol. Every
   service and every restart so arrives at the same ID. Everything else keeps `new_id`.
4. **An instrument says what kind of contract it is.** `Instrument` gains
   `underlying_instrument_id`, `option_type`, `strike`, `exercise_style`, `settlement_type` and
   `listed_at`, all null for anything that is not a contract. `listInstruments` can filter by
   underlying and by status. The master refuses a contract with a term missing.
5. **An expired contract is `DELISTED` and stays.** A past position or a backtest can still
   name it; it has a final value and no bid or ask, `fresh_quotes` leaves it out, and its
   candles stop at expiry.
6. **Prices are worked out from the underlying** (`aadhi_data.synthetic.pricing`, now `aadhi_sdk.contract_prices`), in
   `Decimal` under one fixed context, so they are as reproducible as every generated price:
   a future is the underlying plus interest to expiry, an option is the Black-Scholes value,
   a put follows from the call by parity, and at expiry each is worth what it pays. A quote
   is never below one tick. The existing generated series are untouched and
   `GENERATOR_VERSION` stays; derived prices have their own `PRICING_VERSION`.

## What the prices assume

- One fixed interest rate (6.5% a year), a placeholder.
- One volatility per underlying, the long-run figure the generator itself uses, the same for
  every strike and month. There is no smile and volatility never moves, so a strategy that
  trades volatility cannot be tested on these prices, and option prices here are kinder to a
  seller in a wild week and to a buyer in a calm one than a real market would be.
- No dividend. A contract whose underlying has any recorded corporate action is not priced
  at all, rather than priced wrongly; the contract terms would have to change with it.
- Volume is a fixed multiple of the underlying's, the same for every strike.

## Consequences

- Nothing is tradable yet. The eligibility table (record 0033) is unchanged and is opened by
  a later record, when margin, expiry and settlement are proven by tests.
- The ledger needs the final settlement price as a recorded fact, and risk needs expiry as a
  fact; both come with their parts.
- Futures and options on single shares, which settle by delivery in India, are not listed.
- Selling a future short and selling an option without a bought option that caps the loss
  stay refused in the first release, by the owner's coordinator's choice of 24 December 2026.
- No text may say that any contract or strategy is or will be profitable.
