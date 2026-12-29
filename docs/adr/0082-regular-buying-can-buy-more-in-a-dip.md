# 0082. Regular buying can buy more in a dip, with a cap on the money

Status: Accepted, 29 December 2026

## Context

Regular buying (DCA) bought the same amount at a fixed rhythm, whatever the price. The owner
asked for the common kinds of automatic trading. The most common one the platform lacked is
regular buying that buys more while the price is low, which other platforms offer in several
forms, some of them with every buy larger than the last.

## Decision

- **`params.dip` of a DCA strategy** names an average of the closes (2 to 200 bars), how far
  below it a dip is, and a multiple above 1 and at most 5. A regular buy is the multiple of the
  usual amount while the close is that far below the average, and the usual amount otherwise,
  also while the average has no value yet. It changes only the size of a buy: the same buys
  are made on the same bars.
- **The money is capped, always.** A dip needs `max_buys`. A price that only falls is bought at
  the larger amount every time, so the most that can be spent on one instrument is the amount
  times the multiple times the number of buys, until a take profit starts the count again. The
  buys are counted for each instrument, so several instruments spend that much each. The
  description says the figure and that it is for each instrument. One larger buy must fit in
  the money set aside. For the largest loss the whole of that money is counted as in holdings,
  because the rules do not know how many instruments there will be.
- **No buy grows on the last one.** The multiple is fixed. Sizing in which every buy is larger
  than the one before (martingale) is left out on purpose: it has no bound short of the money.
- **It is hashed, versioned, described and shown as code** with the rest of the rules. Rules
  without it are stored as before, so their hash is unchanged.
- **One template**, "Regular buying, larger in dips": twice the amount while the price is 10
  percent below its 50-bar average, 52 buys. Its numbers are round figures and were fitted to
  no prices.
- **Nothing is claimed for it.** It lowers the average buying price while a fall lasts and
  uses the money up sooner. A strategy made from it is tested and judged like any other, and
  the guided start does not use it.

## Consequences

- A release from before this record cannot read rules that have a dip. After going back to
  one, such strategies cannot be tested or run until the newer release returns.
- Plain regular buying worked out its largest loss from the amount times the number of
  buys, as if for one instrument. That was so before this record. It was corrected on the
  same day in a later change: all regular buying now counts the whole of the money, for the
  same reason as with a dip, and its caution says that buys are counted for each instrument.
- The count of buys still starts again only after a take profit. After a stop the count goes
  on, so a strategy that has made all its buys buys no more, as its description says.
- A bot reads 200 bars at most for the average, well inside what it loads.
