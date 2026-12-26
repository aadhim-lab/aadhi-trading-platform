# 0056. A strategy carries what it is for

Status: Accepted

## Context

The specification asks that a user states market, objective, capital and risk limits before
anything else (V3-08.01), in plain language or in visual rules. The builder asked only for rules.
Money and limits came later, on the bot and its mandate, so nobody could compare them with what
the strategy was meant for.

## Decision

- **The goal is part of the specification**, not a note beside it: market, objective, most money
  to use, largest loss to allow. It is hashed, versioned, compared and approved with the rules, and
  changing it makes a new version.
- **A form and plain words are equal.** The fixed patterns of the drafter read the goal from the
  words. A value the form and the words state differently is an issue the user settles; neither
  wins silently. What was not stated is asked for and never assumed.
- **It binds.** Rules that must spend more than the money (a grid, regular buying) are refused. So
  are a backtest on an instrument of another market, and a bot in another market or currency,
  with more capital, or under a mandate that allows a larger loss. If risk cannot be asked for the
  mandate, the bot is not created.
- **The mandate stays the limit.** Risk enforces the mandate on every order as before. The goal
  only narrows which mandate a bot of this strategy may have.
- **Cautions are not refusals.** Rules that do not fit the objective, or that could lose more than
  the stated loss, are pointed out before saving. They are arithmetic on the rules, not a forecast.
- **The apps require it for a new strategy; the service does not.** A strategy saved before this
  record has no goal, keeps its hash and works as before.

## Consequences

- A release from before this record cannot read a specification that has a goal. After going back
  to one, strategies with a goal cannot be tested or run until the newer release returns.
- A strategy for both shares and coins cannot be stated as one goal. It is written as two.
