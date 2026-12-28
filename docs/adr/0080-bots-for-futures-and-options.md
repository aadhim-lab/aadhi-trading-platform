# 0080. How a bot holds a future or option, and what its permission counts

Status: Accepted, 28 December 2026

Finishes what [0071](0071-contracts-that-end-and-their-price-jumps.md) and
[0078](0078-simulated-futures-and-options-are-open.md) left open for bots. The code is here
and tested, and stays closed by two constants until a change of its own opens it:
`CONTRACT_SOURCES` in the risk service and `BOTS_MAY_TRADE_CONTRACTS` in the order manager.

## Context

A contract ends without an order. A bot that does not hear of it would go on with money it no
longer has, and its permission (mandate) would not count the loss.

## Decision

**What the permission counts** (risk service)

- What each permission holds in contracts is kept apart (`mandate_contracts`), at its own cost.
  A person can hold the same contract in the same account at another price, or have sold it.
  So whether an order of a bot is a way out is judged by what its permission holds, never by
  the account: a purchase by a bot is always a new position, also where it would close
  a person's.
- When a contract ends, its result is counted against the largest loss of the permission,
  once, from the final price the data service states. Until then the permission opens
  nothing at all, shares included.
- If a person sold some of its units by hand before, a loss still counts in full. A gain
  counts only on the units the account kept, because nobody made the rest. The bot's own book
  does the same.
- An option counts as lost from the moment it is ordered. No option is bought that would take
  what the permission has lost, plus the price of every option it has open or waiting, past its
  largest loss, and nothing else is bought once that sum has reached it. Realised losses
  on shares and futures can still pass it, as before.
- A future counts by what it has realised, as shares do. Its full value counts as capital,
  together with the shares, whichever was ordered first.
- A permission for an instrument covers the contracts on it. Whether a strategy trades those is
  part of the strategy version, which the permission names too and which never changes.
- Under a permission contracts are only bought and then sold. A bot never sells an option it did
  not buy, although a person may do so against cover.

**What the bot does** (order manager)

- It chooses with the same class as a backtest (ADR 0079). The choice and its reason are in
  the stored plan and in the signed record before the order is sent.
- It holds one contract at a time. The next is bought on a later candle, only when the sale of
  the last one is filled. A sale whose outcome is unknown holds up everything until the order
  manager has reconciled it. If the next purchase is refused, the bot says why and waits for a
  new signal of its rules.
- The end of a contract is booked once, from the same final price, less the same tax as in the
  ledger. Until that is known nothing is bought. This also happens for a bot that is paused,
  halted or stopped, and such a bot names the contract it still holds and what becomes of it, until it has ended.
- The guard against wrong prices compares the underlying's candle with its quote. For the
  contract a purchase needs a candle and a quote that agree. A sale never waits for that.
- A split or bonus issue of the underlying stops a bot that holds a contract on it.
- A bot for options is only created if its largest purchase fits the loss its permission allows.

**What is learned from tests** One position is one trade, over all the contracts it was held
in, so a move to the next contract teaches nothing. Research is not told the signals of these
bots yet: its forecasts are for the instrument, not for a contract on it.

## Consequences

- The bot reads the final price from the data service, as the ledger and the risk service do.
  It does not wait for the ledger's entry. All three work from one fact that never changes.
- A sale by hand whose outcome is still unknown when the contract is counted is not taken off
  the units the account kept. If it turns out to be filled, the permission has counted a gain
  too much, so it errs towards too much room. Accepted for the simulated beta.
- The tax is rounded for the bot's part and for the account's whole position. The two can
  differ by a hundredth of a rupee.
- A gap can take a future through its stop. The permission then stops the next purchase, not
  the loss that has already happened.
- No text may say that such a bot is or will be profitable.
