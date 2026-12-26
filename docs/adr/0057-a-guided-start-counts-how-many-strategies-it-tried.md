# 0057. A guided start tries more strategies and counts how many it tried

Status: Accepted

## Context

The guided start of records 0047 and 0053 tried three strategies on one coin. On three years of
real prices none passed, which is an honest answer. But one of the three, the slow average cross,
makes 6 to 24 trades in the part of the test that counts, and the research gate asks for 30, so it
could hardly ever pass. More strategies on more coins give more chances to find something.

They also give more chances to be lucky. The gate judges one strategy: the low end of its likely
results, below which one in twenty falls, must be above zero. The best of twenty clears that by
luck far more often than one does.

## Decision

- **Five strategies, four coins.** Rules version `guided-start@3` tries a fast average cross, the
  channel breakout, the oversold bounce, a dip in a rising price and a return into the usual price
  band. Each runs on BTC, ETH, SOL and XRP in rupees, the coins the platform has rupee prices for,
  and on the broad market ETF. That is 20 strategies on an exchange's real prices and 25 on
  generated ones. The slow cross is left out: it stays a template of the builder.
- **The list is fixed before any result.** The new rules were chosen by how often they trade on
  made-up prices, never by a result on real ones. Costs are why the list stays short of
  busier rules: a purchase and a sale of a coin cost about 2.4 percent together.
- **The number tried widens the margin.** In a plan with `n` strategies the low end is moved out to
  where one in `20 n` falls (Bonferroni's correction, on compounded growth, from the figures every
  test already has). It must still be above zero. The gate itself is unchanged and still has to be
  passed first, so nothing passes now that would have failed before. A strategy that could not be
  tested counts too. The answer says when a strategy failed for this reason alone.
- **The same in the daily check.** An autopilot of such a plan names a strategy by the same margin.
- **A plan keeps its rules.** Plans and autopilots made under versions 1 and 2 go on with their own
  strategies and without the wider margin, as their person approved them.
- **Real and generated prices are never mixed**, now also when the person names the market: once
  one coin has real prices, the coins with generated ones are left out.
- **The bots of a plan count as one** towards the 50 an account can have, because only one of them
  may buy at a time. Otherwise the third monthly renewal would have been refused.

## What was measured

3,600 made-up sets of four coins without any pattern, a third each with no, a strong and a very
strong general rise. The figure is how many plans named at least one strategy, whatever its fall.

| Rules | Plans in which something passed by luck |
|---|---|
| Three strategies on one coin, as before | 9 |
| Five strategies on four coins, margin unchanged | 146 |
| Five strategies on four coins, wider margin | 9 |

The measurement ran the strategies without tuning and left out the gate's check for overfitting,
so real rates are lower. It compares the three rows; it is no estimate of any of them.

## Consequences

- More is tried and each has to be clearer. Most plans will still end with nothing suggested.
- A plan takes a minute or two instead of seconds. The resampling behind the range of likely
  results was made about three times as fast, with the same figures to the last digit.
- The person approves up to 25 versions and their bots with the one confirmation, and the screens
  show a list that long one line each, with reasons and figures on request.
- The coins move together, so the correction is stricter than it would have to be.
- The margin counts one plan only. A plan that names one market tries fewer strategies, 5 instead
  of 25, so its margin is narrower. A new plan, also one that differs in nothing but the largest
  loss, starts counting again. Somebody who makes plan after plan until one passes has tried more
  than any of them says.
- The bot lists on web and phone read every page. An autopilot can own well over a hundred bots
  after a few renewals, and one from an early month may still hold something.
- The daily repeats of a test are still not counted. They read nearly the same prices each day;
  record 0051 says what that means.
