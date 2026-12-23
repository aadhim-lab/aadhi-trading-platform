# 0020. The ledger books by replaying trades, and never infers cash or prices

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 12 requires an append-only, balanced, double-entry ledger with lots,
configurable cost basis, corrections by reversal, and reports that separate actual from
simulated. The first thing a user does is upload a broker tradebook. Tradebooks arrive in
any order (last year's file after this year's), contain corrections, start in the middle of
a holding's history, and carry no cash balance, no charges and no market prices. The data
service serves no price for a real exchange symbol without a licence (ADR 0015).

## Decision

- **Trades are facts; postings follow from them.** A trade is stored once and never
  changed. What it posts is decided by replaying every effective trade of its instrument in
  execution order (`aadhi_ledger.book.replay`, a pure function). When a late or corrected
  trade changes the booking of later trades, the ledger posts a reversal of each posting
  group that is no longer right and posts it again. Entries are never edited or deleted;
  PostgreSQL refuses it with a trigger, and a deferred constraint trigger refuses a
  transaction that leaves a posting group unbalanced.
- **Cost basis** is FIFO by default and can be average cost
  (`AADHI_LEDGER_COST_BASIS`), fixed per account when the ledger first sees it. FIFO figures
  are exact products. Average cost rounds the cost of a partial close half-even to 12 places
  and gives the remainder to the close that empties the pool, so nothing is lost.
- **Arithmetic is exact or it fails.** Booking runs in a decimal context that raises on any
  inexact result; the only rounding is explicit, through `aadhi_sdk.money.divide`.
- **Fees are an expense, not cost.** Each recorded fee component has its own ledger
  account. Gross P&L excludes fees; `net_pnl` subtracts them.
- **Two funding accounts.** A paper fill moves `cash:<CUR>`, which the platform tracks from
  the simulated opening balance in `account.opened/v1`. An imported trade moves
  `broker:<CUR>`: the money is at the user's broker and its balance is not known, so an
  imported account reports no cash and `cash_tracked: false`.
- **Nothing is inferred.** A position without a served price has no market value, and the
  reason (`NOT_LICENSED`, `NOT_YET_AVAILABLE`) is in `absences`. Totals then cover only
  what could be valued and `valuation_complete` is false. A position in another currency
  than the account's is left out of the totals and named, because no conversion rates are
  recorded yet. More sold than bought is shown as recorded with `SOLD_MORE_THAN_BOUGHT`.
- **`simulated` is true when anything in the figure is simulated**: a paper fill or a
  synthetic price. A portfolio of imported trades with no price is the user's own record
  and is `simulated: false` with `source_confidence: USER_IMPORTED`. It is never called
  broker-verified.
- **Events come in through `POST /internal/v1/ledger/events`** until the bus relay exists
  (ADR 0012). The caller is the service that owns the topic, with its service token; the
  tenant is the token's. Delivery is idempotent by event ID, and a fill also by venue,
  account and execution ID. An event that cannot be booked is kept, opens a reconciliation
  case, announces `reconcile.exception/v1`, and is tried again when delivered again.
- **The risk and cost-analysis services read portfolios** with `service:risk` and
  `service:tca`. Nobody but the topic owners can write.
- **Reports are stored snapshots**, generated in the request, downloadable with the
  caller's token for 24 hours. CSV and JSON carry the same rows.

## Consequences

- Booking an event costs a replay of that instrument's trades in that account. This is
  linear in the instrument's history and fine for tradebooks; a very active bot account
  will want a checkpoint of lots later.
- Not built yet: settlement dates, dividends and corporate actions, funding and borrow,
  conversion between currencies, deposits and withdrawals other than the paper opening
  balance, reconciliation against a venue statement, PDF reports, and a way for a person
  to resolve a reconciliation case by hand.
- Until the import service (or the relay) delivers its outbox to the endpoint above,
  confirmed imports do not reach the ledger.
