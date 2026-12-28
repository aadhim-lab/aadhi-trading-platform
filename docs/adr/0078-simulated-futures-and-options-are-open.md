# 0078. Simulated futures and options at generated prices are open to people

Status: Accepted, 28 December 2026

## Context

The eligibility table (ADR 0033) refused futures and options because the simulator did not
model margin, expiry, settlement and exercise. It now does: contracts and charges (ADR 0070),
their end (ADR 0071), the option chain (ADR 0072), and margin and the largest loss (ADR 0076).
A test follows a future and a covered sale from the order to the cash settlement on the whole
platform, and the cash agrees with the published final prices.

## Decision

- **The two rows for generated prices open.** This replaces, for futures and options at
  generated prices only, the row of ADR 0033 that refuses markets the simulator does not
  model. The table's version is 2. Everything else in ADR 0033 stands: the row is marked
  unconfirmed by a lawyer, and real money is refused everywhere.
- **Real prices stay closed**, for the same reason as for shares: the regulator's warning
  about simulated trading at the real prices of listed companies.
- **Only a person may order them** (`contract_by_person`). An order of a bot, a mandate or a
  strategy version is refused, and so is one that was made from an AI idea, because a mandate does not see what a contract realises at its
  end, so its loss budget would not hold.
- **An option has its own limit on the gap between bid and ask**, 10 percent. Everything else
  keeps 2 percent. The limit protects against a bad quote and a costly fill, and 2 percent of
  a small price is less than one price step. The check keeps its name (`max_spread_pct`) and
  records the limit that was used. An option quoted on one side only cannot be opened, and
  closing is never held back by the gap.
- **The largest loss is shown before the order.** The order preview on the web and on the
  phone states it, with the margin and whether the rate is assumed.
- **A margin that is no longer covered is told.** The monitor compares what the futures and
  options need with the free cash. If it is more, the account gets one notice
  (`MARGIN_SHORT`), which ends when the cash covers it again. Open orders that would add to a
  position are cancelled, as for a loss limit. Nothing is closed for the person, and the
  notice says so. Waiting purchases count in what is needed. If only they make it short, they
  are cancelled and the notice ends at the next check. When a price is missing, nothing opens and nothing ends.

## Consequences

- The legal rules `FUTURE:GENERATED` and `OPTION:GENERATED` are on the register (migration
  0014), so an operator can suspend either market at once, as any other (ADR 0049).
- An account's own limits apply as before. One lot of the simulated index future is worth more
  than the largest order of many practice accounts, so the limit has to be raised first.
- A very cheap option cannot be bought, on purpose. With 0.10 between bid and ask it has to
  cost about 1.00 to pass the 10 percent, and below that much of the money, at the bottom
  half of it, would go into the gap.
- Bots, backtests, short futures and the futures and options of single shares are later work.
