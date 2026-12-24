# 0048. Booking simulated futures and options: daily settlement in cash, and the end at a stated price

Status: Accepted, 24 December 2026

## Context

Record 0046 lists simulated futures and options and gives them prices. This is the second
part: what the ledger does with a trade in one. Nothing is tradable yet. The eligibility
table (record 0033) is unchanged, and it is opened only after the simulated venue and the
risk service have their parts.

Until now the ledger booked a future as if it were a share: its full contract value left the
cash account when it was bought. That is not what happens to anyone who holds a future, and
it would make cash, equity and every limit worked out from them wrong.

## Decision

1. **Settlement prices are facts the data service states.** `listSettlementPrices` gives a
   contract's price at the close of every completed session (`DAILY`) and the price it ended
   at (`FINAL`, worked out from the underlying's close, zero for an option that expired
   worthless). A stated price never changes. The ledger keeps each one it used in
   `ledger.settlement_prices`, per workspace and append-only, and books against those rows.
   It never books against a quote.
2. **A future is not paid for.** A trade in a future moves no cash for its value, only its
   fees. Each day's settlement price pays or collects the difference to the price the
   position was carried at, in cash against realized profit and loss, and the position is
   carried at that price from then on. Closing pays the difference since the last
   settlement. The days and the close together always come to exactly quantity x (exit -
   entry) x multiplier, whichever days were settled and in whatever order trades arrived.
3. **An option is paid for in full.** Its price is paid when bought and received when sold.
   A day's settlement price moves no money for an option.
4. **Every contract ends at its final settlement price.** Whatever is open then is closed at
   that price as a closing trade would close it: a future pays its last difference, a bought
   option receives what it pays, a sold option pays it. Nothing is delivered. A trade timed
   at or after the expiry is not booked; it opens a reconciliation case.
5. **Settlement is booked by replay, like everything else** (record 0020). Settlement prices
   enter the replay as dated steps beside the trades. A fill that arrives late, or a
   correction, books the affected days again: the old postings are reversed, never edited.
6. **The ledger settles before it answers.** Before positions or a portfolio are read, the
   ledger asks the data service for the settlement prices of the account's open contracts,
   at most once a minute per contract, records them and books them. When the data service
   cannot answer, nothing is booked: the position stays as it was and has no current value,
   so a total that contains it says it is incomplete.
7. **What the figures of a future mean.** `cost_basis` and `average_cost` are what it has
   been carried at since the last settlement. `market_value` and `unrealized_pnl` are the
   difference since then, which is all the position is worth to its holder. The new
   `notional_value` is the full contract value. A portfolio's equity counts a future at its
   `market_value`; gross and net exposure count it at its `notional_value`; `positions_cost`
   leaves it out.
8. **Reconciliation of a futures order compares the whole instrument.** A future's fill has
   no cash of its own to compare, so the cash check is: value sold less value bought, plus
   what is still carried, less fees, against all cash posted for the instrument.
9. **The gains and losses report has a line for each day's settlement** of a future, beside
   the lines for what was closed, so that the report adds up to realized profit and loss.

## What is not modelled

- **Margin is not posted.** It is money set aside, not spent. How much must be set aside,
  and what happens when there is too little, belong to the venue and risk parts.
- **Charges on a final settlement** can be booked (a rate on the settled value, rounded
  half-up to two places) but no rate is set yet. The fee schedule for contracts comes with
  the venue part, each figure marked as sourced or assumed.
- **Corporate actions on a future** are refused rather than guessed. No listed contract has
  an underlying with one (record 0046).
- **Delivery.** Every listed contract settles in cash.
- A settlement price is booked when the account is next read, with the time it took effect.
  An account nobody reads is settled late, never wrongly.

## Consequences

- An account's cash now moves on a day it did not trade, when it holds a future.
- `Position` gains `margined`, `notional_value`, `expiry`, `settled_through` and
  `final_settlement_price`. Nothing was removed or renamed.
- A reader that took `market_value` of a future for its contract value must use
  `notional_value`. Portfolio `gross_exposure` already does.
- No text may say that any contract or strategy is or will be profitable.
