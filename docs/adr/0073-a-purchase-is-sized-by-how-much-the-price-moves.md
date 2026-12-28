# 0073. A purchase can be sized by how much the price moves

Status: Accepted

## Context

A rule strategy gave every instrument the same share of the account, whatever it did. A coin that
moves 7 percent a day then carries more than twice the risk of one that moves 3 percent, and the
largest falls of a test came from the wildest instrument. The guided start also tested every rule
on one coin at a time with stops of a few percent.

The 20 strategies of a guided start (record 0056) were measured with the platform's own engine,
cost model and gate on three years of daily prices to 28 December 2026. None passed. 16 of the 20
ended with a loss, 11 of them lost more than half, and the costs of a test were 18 to 84 percent
of the money it started with. The three rules that buy a falling price lost on every coin except
one, and also when they were run on all coins together and on two earlier periods.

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
  Their numbers were chosen on prices up to 28 December 2023 only.
- **The gate, the margin for the number tried and the guided start are unchanged.** Nothing passes
  more easily because of this record.

## What was measured

Each row is one walk-forward test of four coins together (three in the first period), 100,000 to
start with, the rupee crypto cost model, results after all costs on the part of the test that was
not used for tuning. The first two periods were used to choose; the third was looked at once,
afterwards.

| Period | Template | Result | Buy and hold | Largest fall | Costs | Research gate |
|---|---|---|---|---|---|---|
| 2018 to 2020 | Slow breakout | +82.0% | +175.5% | 21.3% | 11,226 | Not passed: a loss is among the likely results |
| 2018 to 2020 | Filtered trend | +95.9% | +175.5% | 26.4% | 22,545 | Not passed, same reason |
| 2021 to 2023 | Slow breakout | +60.0% | +61.6% | 35.7% | 13,321 | Not passed, same reason |
| 2021 to 2023 | Filtered trend | +61.8% | +61.6% | 41.8% | 26,277 | Not passed, same reason |
| 2024 to 2026 | Slow breakout | +29.4% | -1.8% | 21.2% | 16,499 | Not passed, same reason |
| 2024 to 2026 | Filtered trend | +44.2% | -1.8% | 30.3% | 29,432 | Not passed, same reason |

On the first two periods, sizing the slow breakout this way took the largest fall from 27.1 to
21.3 percent and from 49.1 to 35.7 percent and the costs down by about 40 percent. It also took
the result down, from 128.1 to 82.0 and from 118.0 to 60.0 percent: less is invested.

The prices were Binance's public daily prices in US dollar stablecoin, not the rupee prices of the
exchange the platform reads, and they are not in the repository. The measurement compares rules
with each other. It is past data in simulation and says nothing about what any rule will do.

## Consequences

- Neither template passes the research gate on any of the three periods. Three years are too
  short to tell a result of this size from luck, and the gate says so.
- A guided start does not use these templates yet. That needs a new rules version that tests a
  rule on all coins together, which is a change of the contract and of both apps.
- A release from before this record cannot read rules that have sizing. After going back to one,
  such strategies cannot be tested or run until the newer release returns.
- The goal's caution about what is lost at the stops still counts the whole allocation, so for
  sized rules it overstates the loss.
