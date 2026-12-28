# 0079. Strategies may buy futures and options, and are tested on the exchange's own formula

Status: Accepted, 28 December 2026

Changes one line of [0019](0019-strategies-as-data-backtest-realism-and-the-research-gate.md):
derivatives can now be expressed. The rest of it stands, also that a strategy is long only and
borrows nothing.

## Context

A person can order simulated futures and options (ADR 0078). Bots and backtests cannot. A bot
may only run what a test has judged, so the test comes first. Bots follow in a record of their
own, and until then the order manager refuses a bot for such a strategy.

## Decision

- **One optional field on the specification.** `contracts` says what is bought instead of the
  instrument the rules read: its future, or a call or a put at the money. The rules, the
  indicators and the candles stay those of the underlying. The field fits rule strategies on
  one instrument. A grid, regular buying, rebalancing and sizing by movement are refused with
  it. A specification without it is written, hashed and tested as before.
- **Bought only, and paid in full.** An option costs its price, and a future is bought with its
  full value set aside. So no more can be lost than the money of the test.
- **Fixed rules choose the contract** (`aadhi_research.strategy.contracts`): the nearest end
  that is at least `min_days` away, and the strike nearest to the price, only among contracts
  that were listed by then. `close_days` before its end the contract is sold. The next one is
  bought after that sale is filled, if the exit rule does not hold. A bot will use this same
  class.
- **Stops and targets count from the price of the contract.** A small fall of the underlying
  can be a large one of an option.
- **Moving on renews no stop.** It is no decision, so what the earlier contracts of a position
  made or lost counts towards its stop, trailing stop and target, measured on what the first
  contract cost. A position already past one of them is not moved on. An option can still lose
  all that was paid for it in one gap, after earlier ones lost, and the caution to the author
  counts that.
- **Prices come from the exchange's formula**, which moves to `aadhi_sdk.contract_prices` so
  that both use one function. The volatility is the exchange's one fixed figure, never measured
  from candles. The pricing version, interest rate, volatility, the terms of the contracts and
  the costs of the baseline are part of a run's fingerprint. A contract's status is not, so the
  same test gives the same fingerprint after a contract has ended.
- **A contract still held at its end** is settled in cash at the underlying's close, less the
  tax on that value. One that ends worthless is a loss of all that was paid.
- **The gate stays `research-gate@1`**, with two things made strict. Fills that move a position
  to the next contract or settle it are no decisions, so they do not count towards the 30
  trades, but they pay all costs. And the result to beat is holding the underlying with the
  same money, at `sim-conservative-v1`.
- **The result says what it is.** It is marked synthetic even when the underlying's candles are
  real, and the cost model shown with it says that this tests when the rules buy and sell, not
  whether an option was cheap. A test whose money does not pay for one lot fails with that
  reason instead of showing an empty result. Later purchases that the money no longer paid for
  are counted in the result.

## Consequences

- Costs come from two new models, `sim-futures-v1` and `sim-options-v1`. A test proves that
  they are never less than what the simulated exchange charges.
- The exchange publishes its volatility to six places, so a price in a test can differ from the
  exchange's by one tick.
- Volatility never moves here (ADR 0046). A strategy that lives from changes in it cannot be
  tested, and an option buyer's result is kinder or harsher than a real market would give.
- Selling options, short futures, more than one contract at a time and contracts on single
  shares stay out.
- No text may say that such a strategy is or will be profitable.
