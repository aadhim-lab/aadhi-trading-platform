# 0057. A strategy carries what it is for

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
- **A sum is read in full or not at all.** "Up to 5000 per order", "5,000 to 10,000" and two
  different budgets are listed as not understood and leave the field empty. A sum without a
  currency is shown in rupees and takes the currency the person then chooses. The API refuses to
  save a description whose limits it could only read in part.
- **It binds.** Rules that must spend more than the money (a grid, regular buying) are refused, for every value they may be tuned to. So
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
