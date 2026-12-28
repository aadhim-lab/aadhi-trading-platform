# 0081. Bots may trade simulated futures and options

Status: Accepted, 28 December 2026

Supersedes, for bots, the point "Only a person may order them" of
[0078](0078-simulated-futures-and-options-are-open.md), and the two closed constants of
[0080](0080-bots-for-futures-and-options.md). Everything else in both stands.

## Context

0078 kept bots out because a permission (mandate) did not see what a contract comes to at its
end. Since 0080 it does, and so does the bot's own book. A test over the whole platform
(AT-17.22) follows one bot from its first purchase, through the move to the next contract, to
the end of a contract it still held. Its book, the ledger and its permission state the same
result.

## Decision

- **A bot may order futures and options, in simulation and at generated prices only.**
  `CONTRACT_SOURCES` in risk now names a person and a bot, and `BOTS_MAY_TRADE_CONTRACTS` in the
  order manager is on. A bot's order names the bot, its permission and its strategy version. An
  order from an AI idea or a rebalancing is refused as before. The eligibility table is
  version 3.
- **Switching it off locks nobody in.** Without the bot in `CONTRACT_SOURCES` risk refuses
  every purchase, and still takes a sale of what the permission itself holds.
- **A bot buys no more than the quote offers.** The exchange offers a few lots at a time, and
  risk refuses an order for more. The bot does not add to the position later.
- **Three ready-made strategies**: the future or a call while the trend is up, a put while it
  is down. Each says before anything is saved how it loses money.

## Consequences

- A backtest knows the volume of a candle but not what was on offer, so with much money a bot
  can hold far less than its test did. The ready-made strategies, the user guide and the first
  entry of such a bot say so.
- What a contract costs in these tests comes from a formula. It says nothing about the
  contracts of a real exchange, and nobody may read it as a forecast.
- The guided start does not use futures or options.
