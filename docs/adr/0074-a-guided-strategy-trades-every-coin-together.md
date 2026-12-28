# 0074. A guided strategy trades every coin together, and the accepted loss sets how much it holds

Status: Accepted

Changes records 0047 and 0056 for new plans. Plans and autopilots made under rules versions 1 to
3 keep their own strategies, margins and bots.

## Context

Record 0073 measured the guided start of record 0056: 20 strategies, each on one coin, with a stop
of half the accepted loss. On three years of daily prices none passed and 16 lost money after
costs. Three things stood out.

- **The stop was inside an ordinary day.** Somebody who accepts 10 percent got a stop of 5
  percent. A coin moves that far without anything having changed, so positions were sold and
  bought back, and each round costs about 2.4 percent.
- **One coin is little evidence and much risk.** A rule on one coin makes few trades in two and a
  half years, and its whole result hangs on that coin.
- **Twenty were tried.** Each of them then has to pass by the margin of twenty (record 0056).

## Decision

Rules version `guided-start@4`:

- **A strategy trades all the instruments of its market together.** One candidate per template
  holds BTC, ETH, SOL and XRP in rupees, each with an equal part of what may be held. Its test,
  its bot and the mandate name all of them (`instrument_ids`; `instrument_id` stays the first and
  `symbol` lists them, so an older client still shows the plan).
- **Two templates**, those of record 0073: the slow breakout and the filtered trend, both sized by
  how much a price moves. The three rules that buy a falling price are left out. On real prices
  two strategies are tried, on generated ones four.
- **The 20 strategies of version 3 count as tried too.** This list was made after their results
  on the same three years were seen, so a strategy of it is the pick of 22 or 24, not of 2 or 4.
  The margin of record 0056 is taken for that number, which widens it by about 1.7 times where 2
  alone would widen it by about 1.2. The check says in words how many were counted and that 20
  of them were on the earlier list. A later version that makes its list from this one counts
  them as well.
- **A bot of a plan trades exactly what was tested.** The order manager is told the instruments
  of each version and refuses a bot of the plan that names fewer, more or others, so that an
  older app which sends one coin cannot run a four-coin test on one coin.
- **The stop is 15 percent for every plan.** The accepted loss sets how much is held instead:
  `limits.in_use_pct` is the share of the money that may be in holdings at once, chosen so that
  all of them sold at their stops lose half the accepted loss (for 10 percent accepted: a third of
  the money). A purchase sized by movement is scaled by the same share. The other half stays the
  mandate's limit on closed losses.
- **The largest order is said beforehand.** Each candidate carries `largest_order`, about the
  largest single order its bot asks for. Web and phone hold it against the account's limit on one
  order before anything is turned on, name the limit and lead to the Risk screen. Nothing raises a
  limit by itself.
- **Unchanged:** the research gate, the choice that never reads a return, none as an answer, practice only on request, real and generated prices never mixed,
  one bot of a plan buying at a time, and every order through mandate and risk.

## What was measured

The candidates exactly as the rules now make them, 100,000 to start with, the rupee crypto cost
model, results after all costs on the part of each test not used for tuning. The lengths and the
sizing were chosen on the first two periods. The third was looked at once for those numbers; the
filtered trend's stop then went from 10 to 15 percent to have one stop for every plan, so its
third row is a second look. The design itself, which rules are on the list and that they trade
every coin together, was decided after the 20 strategies had been seen to fail on that third
period, so none of its rows is untouched evidence for the design.

The four coins are ones known today to have lasted and done well enough. Coins that vanished are
not in the table, so every row, buy and hold included, looks better than it could have been
known to at the time.

| Period | Loss accepted | Strategy | Result | Buy and hold | Largest fall | Costs |
|---|---|---|---|---|---|---|
| 2018 to 2020 | 10% | Slow breakout | +24.3% | +175.5% | 8.9% | 3,272 |
| 2018 to 2020 | 10% | Filtered trend | +31.0% | +175.5% | 11.3% | 5,706 |
| 2021 to 2023 | 10% | Slow breakout | +21.1% | +61.6% | 14.2% | 4,212 |
| 2021 to 2023 | 10% | Filtered trend | +26.9% | +61.6% | 16.1% | 7,401 |
| 2024 to 2026 | 10% | Slow breakout | +11.1% | -1.8% | 8.1% | 4,625 |
| 2024 to 2026 | 10% | Filtered trend | +17.0% | -1.8% | 12.8% | 8,174 |
| 2024 to 2026 | 20% | Slow breakout | +21.0% | -1.8% | 15.0% | 10,135 |
| 2024 to 2026 | 20% | Filtered trend | +30.4% | -1.8% | 23.1% | 17,572 |
| 2024 to 2026 | 30% | Slow breakout | +29.4% | -1.8% | 21.2% | 16,499 |
| 2024 to 2026 | 30% | Filtered trend | +40.2% | -1.8% | 32.0% | 27,735 |

For comparison, the 20 strategies of version 3 on 2024 to 2026 with a stop of 5 percent: none
passed, 16 lost, the median result was about minus 35 percent, and costs were 18 to 83 percent of
the money.

**None of the rows passes the research gate.** In every one a loss is among the likely results,
and in the two earlier periods simply holding did as well or better. In several rows the largest
fall is above the loss accepted, most clearly in 2021 to 2023. The limits aim at the accepted
loss; they do not hold it.

The prices were Binance's public daily prices in US dollar stablecoin, not the rupee prices the
platform reads, and are not in the repository. This is past data in simulation and no forecast.

## Consequences

- A plan will still usually end with nothing suggested, and its autopilot then stays in cash
  unless the person allows practice. What changes is what is tried and what practice trades.
- A bot of a plan now holds up to four coins, a quarter of its share each. Coins mostly rise and
  fall together, so this spreads the money less than four holdings suggest. The plan says so.
- With a small accepted loss little is invested: at 2 percent about a fifteenth of the money.
  An amount whose parts fall below an exchange's smallest order is tested and found unsuitable.
- A plan takes four tests in place of twenty and is done sooner. Its strategies still pass only
  by the margin of all that were ever tried on these prices, so passing is not easier than before.
- The person approves two to four versions with the one confirmation.
- The acceptance scenarios AT-17.16 and AT-17.17 now count 4 and 2 strategies.
- The order manager compares instruments only for a bot of an autopilot. The single start
  without an autopilot makes its bot without `guided_start_id`, so there the server has nothing
  to compare with: a phone app from before this record that starts the suggested or practice
  strategy that way still makes a bot on the first coin alone. Testers update the phone app with
  the release.
- The notice about the largest order compares one figure with one limit. It does not look at the
  other limits of the account, and a purchase sized by movement is often smaller than the figure.
