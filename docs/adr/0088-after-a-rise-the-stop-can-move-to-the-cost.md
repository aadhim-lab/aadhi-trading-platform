# 0088. After a rise the stop can move to the cost

Status: Accepted, 29 December 2026

## Context

The rules of a strategy can carry three protective exits: a stop loss below the average
cost, a stop that follows the highest close, and a take profit. The owner asked for the
common kinds of automatic trading. A common exit the platform lacked is the stop that moves
up to what was paid once the price has risen, so that a position that was ahead is not
later sold at a loss.

## Decision

- **`risk.breakeven_after_pct`**, above 0 and at most 1000. Once the highest close since
  buying is that far above the average cost, a stop rests at the average cost. The average
  cost includes what was paid in costs to buy.
- **It only ever raises the stop.** The stop is the highest of the stops the rules name, as
  before. Before the rise nothing changes. A property test holds this for any position.
- **It is no stop loss.** Before the rise it protects nothing, so the evidence card still
  says that the rules have no stop loss when this is the only setting.
- **It is no promise of the price.** A stop is filled at the price the market gives. The
  description says that a fall that jumps past the cost is sold lower.
- **It needs no memory of its own.** It reads the highest close that the runtime already
  keeps for the following stop, so a test, a bot and a bot started again from its snapshot
  agree. With regular buying, a later buy changes the average cost and the rule is read
  against the new one.
- **Where it fits.** Rule strategies and regular buying. A grid, a rebalancing strategy and a
  strategy that buys futures or options refuse it, because they hold no single position with
  a stop of this kind. With a take profit it must be the smaller figure, or it would never
  come into force.
- **Older rules are stored as before.** Without the setting it is left out of what is stored
  and hashed.
- The rule templates that offer a stop loss offer it as an optional value. The code view
  writes it out, and its equivalence test covers it.

## Consequences

- No template sets it, so no guided candidate changes and nothing is counted as an attempt
  in the sense of record 0077. Whoever sets it and tests the result has made an attempt of
  their own, which a test counts as it counts every other.
- A position stopped at the cost can be bought again by the entry rule on a later bar, as
  after any stop.
- Selling a part at a first target is not in this record. It needs the runtime to remember
  what was already sold, and follows separately.
- Proved by `test_after_a_rise_the_stop_moves_to_the_cost_and_not_before`,
  `test_moving_the_stop_to_the_cost_only_ever_raises_it` and
  `test_the_moving_stop_is_checked_said_in_words_and_leaves_older_rules_as_they_were`
  (V3-08.01), and by the equivalence test of the code view.
