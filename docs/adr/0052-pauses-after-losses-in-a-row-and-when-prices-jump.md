# 0052. New exposure pauses after losses in a row and while a price jumps

Status: Accepted

## Context

V3-11.07 asks for four triggers that block new risk: the loss of the day, the fall from the
peak, a run of losses, and volatility. The first two were built. Bots now run for weeks with
nobody watching (record 0051), so the other two matter more: a run of small losses can stay
below every money limit for days, and rules tuned on quiet prices are least to be trusted
when prices jump.

## Decision

- **Both live in the risk service and bind every order**, by hand or by a bot. They refuse
  only orders that add exposure. An order that reduces a position is never held back.
- **Losses in a row.** One order that closed something is one trade, in however many parts it
  filled. After `max_losing_streak` losing trades in a row (5 unless the account's limits say
  otherwise, at most 20) the account adds no exposure for 24 hours after the last of them.
  Any trade that did not lose ends the run. When the 24 hours are over the account goes on by
  itself, and one more loss pauses it again. It is a limit like the others: a breach that is
  published once, a notice to the person, and resting orders that add exposure are cancelled.
- **A price that jumps.** The movement of an instrument now is compared with its usual day:
  the median daily range, gaps included, of the 20 trading days before. Now is the larger of
  the last finished day and the way from its close to the current price. At
  `max_volatility_ratio` times the usual (4 unless the limits say otherwise, at most 20) no
  order adds exposure to that instrument, and resting ones that would are cancelled. It ends
  when the price is back and the next day is finished.
- **What is not known.** If the data service does not answer, new exposure is refused. With
  fewer than 11 daily movements nothing is known to be usual: the check records that and lets the
  order go on, because a new instrument would otherwise never trade.
- **No person is needed to end either.** Nothing is halted. A bot that is refused five times
  in a row still halts itself, as before, and then a person looks at it.
- **Older clients keep working.** The limits and the status of an account are answered as closed
  objects, so nothing is added to them. The two new limits are set with the others, and answered
  in `pauses` beside them; `getRiskPauses` tells the run of losses and until when it pauses.

## Consequences

- The numbers 5, 24 hours, 20 days and 4 are chosen, not measured on real trading. On the
  generated prices about 0.4 percent of days reach 4 times the usual movement.
- What a trade realised is before costs, as in the mandate's loss limit, because risk is not
  told the costs of a fill. A trade that gained less than it cost does not count as a loss.
- Trades imported from elsewhere do not count in a run.
- Finished days are asked for at most every five minutes. The current price is asked for with
  every decision, so a jump is seen at once.
- A client that does not know the two limits leaves them out when it saves the others. They then
  return to the platform default, never to no limit.
- Options and futures do not trade yet (record 0048). An option moves many times more than its
  underlying, so its own trigger has to be decided before they do.
