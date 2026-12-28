# 0069. Budgets inside the exposure limit

Status: Accepted, 28 December 2026

## Context

Version 3.0 section 11 wants projected exposure checked by currency, by asset, for correlated
positions, and against budgets per venue and per strategy, with pending orders counted
(V3-11.04). The risk engine had one limit for the whole account and one for each instrument.
An account could therefore put its whole limit on one venue, into one strategy, or into five
instruments that are in effect one position.

## Decision

- **A budget is a share of `max_gross_exposure`, in percent.** A policy may set one for any
  one venue, any one kind of market, any one currency, any one strategy version, and for the
  positions that move together, and may name single venues and strategy versions with a share
  of their own. A share that is left out is 100. So a budget can never be looser than the
  gross limit, and nothing that was approved before is refused now unless a policy says so.
  Budgets are part of the versioned policy and are set by the same people as every limit.
- **Counting is the gross limit's own.** Each instrument counts at the worst case of its
  position with all pending buys, or all pending sales, filled. An order that fits within
  the position, with what is already on its way out, passes every budget: getting out is
  never held back.
- **An order that turns a position round is not getting out** (corrected on 28 December 2026).
  From 490 short to 490 long the account is no larger, and its venue, kind of market and
  currency hold no more than before. But a strategy that sends the order may have held none
  of the short position, and a group that was hedged is not any more. So such an order is held
  to the strategy's and the group's budget on their own figures, like a new one. A strategy
  that is over its share may still close what it holds itself. At first every order that left
  the size alone was let through.
- **The same holds at every limit that pauses an account**: the daily loss, the drawdown, a
  losing streak, a price jump, a thin market, an unknown order and books that differ. A new
  order that would open a position on the other side adds exposure there, however small the
  account ends. An order that already rests is judged by size alone, as before: a stop that
  has become too large, because part of the position was sold, is protection and is not
  cancelled at a loss limit.
  **What this leaves open:** at a pause a new order is compared with the position alone, not
  with what is already on its way out. Two sales that each fit within the position are both
  let through, so that a resting stop never blocks the way out, and if both fill the account
  ends on the other side. The same holds for a strategy over its share that closes what it
  holds. Taking the older order away when the new one comes in would close this without
  closing the way out. That is not built.
- **What is not known counts against the order.** A position whose venue or kind of market
  risk does not know counts in every venue and every kind. An instrument that cannot be
  compared with the order's counts as moving with it, in the direction that makes the group
  larger. A strategy whose own positions are not known is held against everything the
  account has.
- **Moving together is measured, exactly, on the data service's daily prices.** Two
  instruments are compared on the daily returns of the days both traded, at least 15 of
  them. They move together when the correlation is 0.7 or more, against each other when it
  is -0.7 or less. The correlation's square is compared with the threshold's square in
  decimal arithmetic, so there is no root and no float, and the answer is the same on every
  machine. The group is counted net: a short position in something that moves with the
  order's instrument offsets it. An order that makes its group smaller is a hedge and is
  never refused for the group.
- **A strategy's part of a position** is kept from the fills of its own orders
  (`strategy_positions`), follows splits with the position, and is never taken as more than
  the account holds on the same side, since a person may sell by hand what a bot bought.
  Orders placed by hand belong to no strategy. What strategies held before this change is
  worked out by the migration from the fills of their orders; where an instrument was split
  since, its strategies are taken to hold all the account does.
- **Budgets are not lost by leaving them out.** A policy is replaced as a whole, and an app
  that does not know budgets sends none. The ones already set then stay. An empty `budgets`
  object clears them.
- The rules are a module of their own (`aadhi_risk/budgets.py`), pure, called once from
  `engine.evaluate`. Every budget that a policy sets is recorded as a check in every decision.
  One that is left out is the gross limit, which has its own check.

## Consequences

- Up to five more checks in a decision record, one for each budget that is set: `venue_budget`, `asset_class_budget`,
  `currency_budget`, `strategy_budget` (orders of a strategy only) and `correlated_budget`.
- A decision asks the data service for the daily prices of every other instrument the
  account holds, but only when the policy has a budget for positions that move together. They
  are kept for five minutes in the risk service, as before.
- Positions opened before this change do not know their venue until an order in them is
  decided or filled, or the monitor has looked it up (ADR 0071). Until then they count in every venue, which only matters to an account
  whose policy sets a budget.
- Conversion between currencies is still not built, so every position of an account is in
  the account's currency and the currency budget only matters once it is.
- The threshold and the number of days are the platform's, not a policy's. They are
  assumptions to be reviewed by an independent risk reviewer before any real order.
