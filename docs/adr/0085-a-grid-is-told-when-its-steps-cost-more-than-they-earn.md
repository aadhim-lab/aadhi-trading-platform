# 0085. A grid is told when its steps cost more than they earn

Status: Accepted, 29 December 2026

## Context

A grid buys at a level and sells one level higher, so each round trip earns one step on what
the level bought. Nothing set that step against what a buy and a sell cost. In rupee crypto
the fees and taxes of a buy and a sell are about 2.18 percent of the amount, so a grid with
steps of 2 percent loses on every round trip, however often the price crosses its levels. An
author could save such a grid without being told.

## Decision

- **A caution before saving.** For a grid with a goal, the step is set against the fees and
  taxes of one buy and one sell of the order amount. The step is the range divided by the
  levels less one. As a share of the price it is smallest at the top of the range and largest
  at the bottom, and both are said.
- **Which costs.** The cost models that take the goal's market and currency. Where one of
  them is in the currency of the goal it comes before the general simulated ones. Of those
  the cheapest is used, so that no caution is given where any of them leaves something.
- **Only fees and taxes.** The spread and the slippage are left out, because a grid's orders
  rest at their price. The figure is therefore the least a round trip costs.
- **Two wordings.** Where even the largest step is not more than the costs, every round trip
  loses. Where only the smallest is, the round trips of the upper levels lose.
- **A caution, not a refusal.** It is shown with the other cautions of the goal. The rules
  are still saved, and they are stored and hashed as before.

## Consequences

- A step that is more than the costs gets no caution. That says nothing about whether the
  grid gains: the price can leave the range, and what was bought on the way down is then
  held at a loss.
- A grid without a goal has no market or currency to take costs from, and gets no caution.
- A change to a cost model changes where the caution appears.
- Proved by `test_a_grid_whose_steps_cost_more_than_they_earn_is_said_before_it_is_saved`
  (V3-08.01, V3-01.04).
