# 0097. Every bot has a track record, judged by a mark that was fixed before

Status: Accepted, 2 January 2027

## Context

The platform has many strategies and no evidence that any of them earns after costs. The owner asked
for every bot's real result since its start, next to holding and to cash, losses included, private
to them at first. Requirement V3-08.09 asks for the pass criteria to be set before the tests and
names 30 days and 100 trades.

## Decision

- **Every bot that was ever started is listed,** the stopped and the losing ones too. Those never
  started are counted. Leaving out the failures is the usual way such a list deceives.
- **The result is what would be left if everything were sold now:** cash plus holdings at the bid,
  less the costs of selling. While a market is closed the last close counts. While it is open only a
  current quote does: a day without one is not measured and does not count.
- **Holding** is the bot's capital in equal parts in what the bot was given to trade, bought at the
  last close before its first start and sold now, with the costs of both. For futures and options it
  is what they are on. **Cash** earns no interest. Dividends are left out for both.
- **Measured once a day and kept.** The order manager measures every 15 minutes. The row of the day is
  brought up to date; the database refuses to change or delete an earlier one. The start price is
  read once and kept. Only a split or a bonus issue restates it.
- **A stopped bot that holds nothing is over,** and so is its comparison. One that still holds goes on, and a
  sale that fills after the stop still counts.
- **Nothing is guessed.** Without a price there is no figure. After a split that the bot's own record does
  not know, its result is not known.
- **The pass mark, `bot-pass-mark@1`:** 30 measured days, 100 orders that filled, more than cash, more
  than holding, and real prices. The daily changes of its worth, and those of its lead over holding, must
  each be above zero by more than luck usually explains. The second is needed because a rising market
  lifts every bot. A bot
  on generated prices never passes, because we make those prices. Only days measured from now on count
  towards the 30, so no bot passes on results that were known when the mark was set.
- **The more bots, the higher the bar.** The chance that one bot of all that were started passes by luck is
  held near 5% at one look (Bonferroni). It is judged every day, so over many days luck gets more
  chances than that. Stopping the bad ones does not lower the bar.
- **Shown to one workspace only,** the one with the permission of ADR 0044, which has one person in it.
  Everyone else is told that nothing is available. Showing it to customers is a separate decision and
  needs a data licence.
- **It only reads and keeps notes.** It cannot start, stop or change a bot, and nothing acts on a verdict.

## Consequences

- A strategy that buys once a week cannot reach 100 trades in a month. It stays "too early" for long.
- The test against luck takes the days as independent and is looked at every day, so it is rough. It
  sorts out the obvious cases and is no proof.
- Bots that ran before this release show their full result, but their worst fall is known only from the
  first measurement on.
- What a person sells by hand is not in the bot's own record and does not change its result.
- It shows whether bots earn. It does not make them earn.
