# 0089. A part can be sold at a first target

Status: Accepted, 29 December 2026

## Context

A rule strategy sold everything or nothing: at its exit rule, its stop or its take profit.
The owner asked for the common kinds of automatic trading. A common exit the platform
lacked is selling a part at a first rise and holding the rest.

## Decision

- **`risk.first_target`** has `rise_pct` (above 0, at most 1000) and `sell_pct` (above 0,
  below 100). After a close that far above the average cost, that part of what is held is
  sold once at the next price, rounded down to whole lots. A part of less than one lot is
  not sold.
- **Once for a position.** The strategy remembers the instruments whose part was sold. It
  forgets one when nothing of it is held, so the next position has a first target of its
  own. A part that was only partly filled counts as sold. What it remembers is in its
  snapshot, so a bot started again does not sell the part twice. Rules without a first
  target remember nothing, as before.
- **A market order after a close, not a resting limit.** A resting stop speaks for
  everything held. In a bot, units that one resting sale speaks for cannot be sold by
  another, so a limit resting beside the stop would have left the part without a stop once
  the stop had sold the rest.
- **The rest is never without its stop.** The decision that sells the part cancels the stop
  and the take profit for everything and asks for both again in the same decision, for
  what is held less the part. A fall on the very bar on which the part is sold is stopped
  at the stop's price. From the next bar they speak for everything held again. A test of a
  strategy and a bot do the same.
- **A part filled only partly.** The stop of that bar speaks for the rest as planned, so
  what was not sold of the part has no stop until the next bar, when the stop speaks for
  everything held. The part is not tried again: a second try could sell more than the part.
- **No part where an order would be too small.** If the part, or the rest at the close or
  at the price of its stop or take profit, is below the instrument's smallest quantity or
  smallest order value, no part is sold and the stop for everything stays. A rest that its
  stop could not sell would have had none.
- **Where it fits.** Rule strategies only, which buy once and then hold, for the reasons of
  record 0088. With a take profit the first target must be the smaller rise.
- **Older rules are stored as before.** Without the setting it is left out of what is stored
  and hashed. A form that leaves both values empty sends an empty object, which is read as
  no first target; one value without the other is an error.
- The rule templates that offer a stop loss offer both values as optional. The code view
  writes the rule and its memory out. The evidence card on web and phone shows both values
  and does not count them as a stop loss.

## Consequences

- The part is sold at the next price after the close, which can be above or below the
  target. Nothing is claimed for selling early; it lowers what is held and so what can
  still be lost or gained.
- No template sets it, so no guided candidate changes and nothing is counted as an attempt
  in the sense of record 0077.
- The comparison of two versions does not yet warn when this setting or the one of record
  0088 is removed.
- Proved by the tests named `first_target`, `no_part_is_sold` and `replaced_for_the_rest`
  in `services/research/tests/test_strategies.py` (one a property test: at most one such
  sale for a position, never more than its part, everything bought is sold by the end), by
  `test_the_code_sells_a_part_at_the_first_target_exactly_as_the_built_in_strategy_does`
  with and without a smallest order value, by the code view's equivalence test, and by
  `test_a_bot_sells_a_part_at_the_first_target_and_keeps_its_stop_on_the_rest` in
  `services/oms/tests/test_bots.py` (V3-08.01, V3-02.12).
