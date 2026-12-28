# 0073. A purchase can be sized by how much the price moves

Status: Accepted

## Context

A rule strategy gave every instrument the same share of the account, whatever it did. A coin that
moves 7 percent a day then carries more than twice the risk of one that moves 3 percent, and the
largest falls of a test came from the wildest instrument. The guided start also tested every rule
on one coin at a time with stops of a few percent.

The 20 strategies of a guided start (record 0056) were measured outside the platform with its
own engine, cost model and gate. None passed, and most ended with a loss after costs. The
figures were taken out of this record with the tables below (record 0075).

## Decision

- **Sizing is part of the rules.** `params.sizing` of a rule strategy names an average true range
  the rules define and a percentage. A purchase is sized so that the usual move of one bar changes
  the account by about that percentage. It never uses more than the instrument's equal part of the
  allocation, so sizing can only make a purchase smaller. While the range has no value, nothing is
  bought. The size is set when the position is opened and is not adjusted afterwards, so it adds
  no trades and no costs.
- **It is hashed, versioned, described and shown as code** with the rest of the rules. Rules
  without it are stored as before, so their hash is unchanged.
- **Two templates use it**, both meant for several instruments at once: a slow breakout (highest
  high of 55 bars in, lowest low of 20 bars out, stop 15 percent) and a trend rule with a
  long-term filter (10 and 30 bar averages, price above its 100-bar average, stop 10 percent).
  Their lengths and the sizing were chosen on prices up to 28 December 2023 only. The design was
  not: that the templates follow a rise, are sized this way and trade several coins was decided
  after the 20 strategies had been seen to fail on the three years that followed.
- **The gate and the margin for the number tried are unchanged by this record.** Record 0074 puts
  the templates into the guided start and counts the 20 earlier strategies with them.

## What was measured

The tables that stood here were worked out from Binance's public price files. They were taken
out on 28 December 2026 at the owner's decision, because those files are licensed for personal
non-production research only (record 0075). Earlier versions of this file remain in the history
of the repository. In short, and without figures: nothing passed the research gate.

## Consequences

- Neither template passes the research gate on any of the three periods. Three years are too
  short to tell a result of this size from luck, and the gate says so.
- A guided start uses these templates from rules version 4 on (record 0074).
- A release from before this record cannot read rules that have sizing. After going back to one,
  such strategies cannot be tested or run until the newer release returns.
- The goal's caution about what is lost at the stops still counts the whole allocation, so for
  sized rules it overstates the loss.
