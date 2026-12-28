# 0076. Margin and the largest loss of futures and options

Status: Accepted, 28 December 2026

Merged as 0073, a number that another record had taken the same day. The comment in migration
`0013_option_terms.sql` still says 0073, because a migration is never changed once it is merged.

## Context

The simulated exchange lists futures and options on a generated index (ADR 0070), and risk
closes them at their end (ADR 0071). Before anyone may order one, risk has to know two things:
what the account must keep aside for it, and the most the order can lose. A person must see
the second before placing the order. Some positions have no largest loss at all.

## Decision

- **Only positions whose loss has a limit.** A future can be bought and sold again, never
  sold short. An option can be bought, and sold only against bought options of the same kind,
  underlying and expiry that the account already holds, unit for unit. The cover cannot be
  sold while the sale stands. Every open sale counts as filled and no open purchase as cover,
  so two orders cannot use the same cover. Buying back what was sold is always possible.
- **The largest loss is the whole one.** For a bought future it is its full value, as if the
  price fell to zero, and not its margin. For a bought option it is what is paid. For a
  covered sale it is the largest gap to the cover at any price at the end, with nothing taken
  off for the premium received. Charges are not in it.
- **One margin table, marked as assumed.** `aadhi_sdk.margin` holds back 12 percent of a
  bought future's value, nothing beyond the price for a bought option, and the largest loss of
  a covered sale. No exchange stands behind the 12 percent. A fall of more than 12 percent
  loses more than the margin. Every answer names the table's version and `ASSUMED`.
- **Free cash is worked out by risk.** It is the ledger's equity, less what the held shares,
  coins and options are worth now, less what open purchases of those hold back. It is not the
  ledger's cash less open losses, for two reasons. The ledger pays a future's daily result
  into cash, so taking off a loss measured from the purchase price would count it twice. And
  a fill changes cash but not equity, so this figure is right before the ledger has booked the
  fill. A future's gain counts as well as its loss, each at the price now.
  The ledger marks at the last trade and risk at the middle of bid and ask, so of the two the
  one that leaves less cash is used. When the ledger could not price everything, its sum is
  not complete and free cash is not known.
- **What is not known is no.** Missing terms, a missing or old price of something held,
  another currency or a kind of market risk does not know: no new position is opened. Closing
  one still passes.
- **Margin is not spent elsewhere.** An account that holds margin cannot buy shares or coins
  with it (`margin_kept`).
- **The other limits stay and are not relaxed.** A future counts at its full value, not its
  margin, in every limit on exposure. A covered sale counts at its largest loss in the limits
  on order size, position, gross exposure and leverage, because its price says little about
  what it can lose.
- **The person sees it first.** The order preview carries `contract`: largest loss, margin,
  margin in total and free cash.

## Consequences

- Charges are not in free cash, so an order can take it below the margin by its own charges.
  The next opening order is then refused.
- Futures and options still cannot be ordered. The eligibility table refuses them, and a
  later record opens it, after the risk review and with the screens that show these figures.
- The 12 percent needs an independent risk reviewer before any order with real money. Real
  money stays locked in any case.
- An account whose futures fall can have less free cash than its margin. It can then only
  close. Nothing is closed for it, and nothing tells the person yet: the notice comes with the
  screens, and the market does not open without it. The daily loss and drawdown limits still watch it in between.
- Buying back a sold option is allowed even without the cash for it, since refusing would
  trap the account. Cash can then go below zero by no more
  than the cover is worth at the end; opening orders are refused until it is made good.
- The largest loss of a covered sale is not part of the budgets per kind of market, venue or
  strategy (ADR 0069), which count the value of positions.
- A mandate does not see what a contract realises at settlement (ADR 0071). That has to be
  solved before a bot may hold one.
- Selling short, and closing an account that cannot cover its margin, are later work.
- `positions` and `reservations` keep the kind and strike of an option (migration 0013).
