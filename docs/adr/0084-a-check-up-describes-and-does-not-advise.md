# 0084. A check-up of past trades describes and does not advise

Status: Accepted

## Context

A person who imports their history sees holdings and costs, but not what the history says: whether
gains are larger than losses, whether losses are held for longer, whether more is traded after a
loss. That is useful, and easy to get wrong in two ways. It can turn into advice, which needs a
registration the platform does not have. And it can be false, because a trade file is seldom the
whole history.

## Decision

- **It describes.** Figures stand beside each other, after a loss and after a gain. No text says
  what a person should do, gives a score or names a cause.
- **It lives in the ledger**, which has the trades, the pairing of purchases and sales, and the
  splits. Charges come from cost analysis, asked with the caller's own token, so there is one
  estimate of a charge in the platform. Nothing is stored.
- **One order is one trade.** An order that filled in ten parts counts once.
- **Pairs are always oldest first**, whatever method the account's books use.
- **What was bought before the file begins has no result.** Where more shares were sold by the end
  of a day than were bought, the difference was held before, and is taken to be sold first. The
  books show such a sale as a short position; the check-up does not, because every later pair
  would be wrong with it. Futures and options can be sold short, so nothing is taken out there.
- **After charges for all trades of a currency, or for none.** One unknown charge puts every
  result of that currency before charges, and the answer says so.
- **A charge counts only for the order it was worked out from.** Quantity and value must both be
  those of the order now, so a corrected price has no known charge until cost analysis has it.
- **A comparison needs ten cases on both sides.** With fewer it shows the number of cases and no
  figure. Ten is a choice against coincidences, not a test of significance, and the answer says
  that a difference shows no cause.
- **A trade with no time of day** is left out of what needs a time, with the rest of its day. Where a gain and a loss
  could each have come last, the next order is no case of either.
- **For people only.** Every service token is refused, so no AI model reads somebody's habits
  through it.

## Consequences

- Realized profit in the portfolio and the result here can differ, when the file begins in the
  middle, when the books use average cost, and because the portfolio has no charges of imported
  trades.
- A future or option that ended with no closing trade has no result. They are counted, because an
  option that ended worthless is a loss that is then missing.
- Futures and options have no fee schedule yet, so an account with both shows all results before
  charges.
- Paper accounts have no check-up yet.
