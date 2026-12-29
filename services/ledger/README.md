# ledger service

Immutable double-entry ledger, positions, portfolio, P&L and report exports.

| | |
|---|---|
| Work package | WP-07 |
| Lane | Money |
| Contract | [`packages/contracts/openapi/ledger.yaml`](../../packages/contracts/openapi/ledger.yaml) |
| Database schema | `ledger` (own role `svc_ledger`; no other service reads or writes it) |
| Tables | accounts, inbox, trades, ledger_entries, trade_bookings, positions, reconciliation_cases, event_sequences, outbox, reports, journal_notes, journal_note_revisions, orders, order_reconciliations, corporate_actions |
| Events it produces | ledger.posted/v1, reconcile.exception/v1, reconcile.outcome/v1 |
| Events it takes | import.trade/v1, import.applied/v1, trade.fill/v1, order.state/v1, account.opened/v1, market.corporate_action.recorded/v1, market.corporate_action.removed/v1 |

## Failure behaviour

Entries are never edited; corrections are new entries. An event that cannot be booked is
kept and reported, and the account says `EXCEPTION` until it can be.

## Status

Built (WP-07). The decisions are in [ADR 0020](../../docs/adr/0020-ledger-booking-by-replay.md).

- **Booking** (`book.py`, `service.py`): lots, FIFO or average cost, long and short,
  contract multipliers, fees, realized P&L, and one balanced posting group per trade. A
  late or corrected trade reverses and rebooks exactly what it changes.
- **Reading**: `getPortfolio`, `listPositions`, `listLedgerEntries`. Market value comes
  from the data service when asked; a figure with no basis is absent with its reason.
- **Reports**: `createReport`, `listReports`, `getReport`, `downloadReport`. Kinds `PNL`
  (gains and losses by closed lot), `TRADES`, `JOURNAL`, `LEDGER`; formats CSV and JSON.
- **Trade check-up** (`checkup.py`, V3-29.06): `getTradeCheckup` describes the imported trades of
  an account: results after charges, sizes of gains and losses, holding times, and what was
  done after a loss beside what was done after a gain. It describes and does not advise. It
  is worked out when asked and stores nothing. Charges come from the cost analysis service
  with the caller's own token; while any is unknown, all results of that currency are shown
  before charges. Shares sold that were not bought in the file have no result
  ([ADR 0082](../../docs/adr/0082-a-check-up-describes-and-does-not-advise.md)). For people
  only: every service token is refused.
- **Journal notes** (`journal.py`, V3-29.06): `listJournalNotes`, `createJournalNote`,
  `getJournalNote`, `updateJournalNote`, `deleteJournalNote`. A note belongs to an account
  and may point at one trade (a paper fill or an imported trade), an order or an
  instrument. Anyone who holds the account reads it; only its author changes or removes
  it, and only from its current version (`If-Match`). Every change writes a revision that
  cannot be altered and a record in the control service's audit trail, which holds a hash
  of the text and not the text. If the audit trail cannot record the change, the change
  does not happen (503). Notes are for people: every service token is refused, the text
  is stored as plain text, and nothing in the platform passes it to an AI model.
- **Reconciliation** (`reconcile.py`, V3-27.05): `listOrderReconciliations`. When an order
  that came from a recorded decision reaches a final state, the ledger compares the
  quantity the order manager reports filled with the fills it has booked, the position
  with the sum of the instrument's trades, and the cash posted with the fills' value and
  fees. All three agree: `RECONCILED`. Any differs, or a fill could not be booked, or a
  counted fill has not arrived two minutes after the final state: `EXCEPTION`, with what
  was expected and what was found. Nothing is adjusted. An exception is compared again
  with every later delivery for the account, and a changed finding is a new record. Each
  finding is published as `reconcile.outcome/v1` and written by the outbox relay to the
  decision's Passport as its `RECONCILED` event, retried until the Passport has it. An
  order in state `UNKNOWN`, or one with no decision, is never compared.
- **Corporate actions** (`book.py`, V3-02.02): the data service states a split, bonus issue
  or dividend; the ledger applies it to every account of the workspace that held the
  instrument before the ex-date. A split or bonus changes the quantity of the open lots and
  leaves their cost and opening dates as they were; it posts nothing. Only whole shares are
  carried: the fraction left over is shown on the position, and the cash a company pays
  for it is not known to the ledger and is not invented. A dividend posts cash (paper) or
  a broker receivable (imported) against `income:dividend`, gross, because tax withheld is
  not known; a short position owes it. Removing a recorded action reverses what it posted.
  An action recorded ahead of its ex-date takes effect when the position is next read or
  booked on or after that date. A recorded action is a person's own statement and is not
  checked against an exchange. The simulated market's scheduled dividends are not applied
  yet.
- **Settlement** (`settlement.py`, V3-12.01): every trade is given a trade date (the
  market's own day) and a settlement date when it is recorded. Until that date a position
  shows the trade's quantity as unsettled and the portfolio shows its cash as unsettled;
  `GET /v1/accounts/{id}/settlements` lists each trade with its dates and status. The
  cycles are a table in `settlement.py`, each marked SOURCED (a published market rule:
  Indian equities and ETFs settle T+1) or ASSUMED (everything else). None has been
  confirmed with a broker. No exchange holiday list is loaded, so only weekends are
  skipped and each row says `holidays_considered: false`; the simulated exchange has no
  holidays by definition. Settlement is dated, not timed: a trade counts as settled from
  the start of its settlement date in the market's time zone. Settlement moves no money
  between ledger accounts; it is a view of the trades over the same balanced entries.
- **Venue statements** (`statement.py`, V3-12.02): `POST
  /v1/accounts/{id}/statement-reconciliations` takes a statement as data (the executions
  of a period and, when it has them, the holdings and cash at the end of it) and lists
  every difference from the books: an execution on one side only, the same execution with
  a different quantity, price, side, fees or time, an execution listed twice, and holdings
  or cash that differ. A time the statement gives in whole seconds is compared to the
  second, because a fill carries a fraction and a statement usually prints none. The books are taken as they stood at the end of the period. A
  section the statement lacks is not compared and is not named in `compared`. Each finding
  is kept with the statement as given and is never changed; nothing is adjusted to make
  the two sides agree. The statement shape is the platform's own: no broker file format
  has been confirmed, and reading one is the import service's work. A person with the
  account, the import service or the order manager may hand one in.
- **Activity outside the platform** (V3-12.02): when a statement lists an execution the
  books do not have, the ledger records it as an external trade. When every trade agrees
  and cash or a holding still differs, it records a deposit, a withdrawal or a holding
  change; with a trade difference present, the same gap stays an ordinary break, because
  it may simply follow from that difference. Each item is recorded once however many
  statements show it, opens a reconciliation case, is announced as
  `reconcile.exception/v1` and is listed by `GET /v1/accounts/{id}/external-activity`.
  The ledger does not book it. It is cleared when a later statement shows that the books
  have the trade (BOOKED), or that cash or the holding agree again (AGREES_AGAIN), or,
  for a trade, when a later statement from the same venue covers its time and no longer
  lists it (NOT_IN_LATER_STATEMENT): otherwise a mistyped execution could never be
  withdrawn. The item keeps the reason and the statement that cleared it. The portfolio's
  `reconciliation_status` is EXCEPTION while a case is open or the newest statement
  differed, RECONCILED when the newest statement agreed, and NOT_APPLICABLE before any
  statement. When a case closes, the same case (same `case_id`, status RESOLVED) is
  published on `reconcile.resolved/v1`, so that a service that blocked on it can let go.
  Blocking new exposure on an account with an open case is the risk service's decision.
- **Currency conversion** (`fx.py`, V3-12.04): the platform has no licensed currency feed,
  so a person with the account records rates into its base currency (`POST
  /v1/accounts/{id}/fx-rates`), each marked SIMULATED or USER_PROVIDED. The portfolio then
  converts by stated formulas: each closure's profit or loss and each trade's fees at the
  rate in force when the trade executed; unrealized P&L, market value, cost and cash at the
  newest rate. The rate in force is the latest `as_of` not after the time. Products are
  exact, nothing is rounded. Without a rate nothing is converted: the currency is left
  out, named in `absences`, and `valuation_complete` is false. `fx_rates` shows the rates
  used and marks one older than four days stale. The gain or loss from holding a balance
  in another currency while the rate moves is not in realized or unrealized P&L; it shows
  only in equity. Positions and reports stay in their own currency.
- **Settlement currency** (V3-09.17): `GET /internal/v1/accounts/{id}/settlement-currency`
  (`getSettlementCurrency`) gives research, and no other caller, the base currency an account
  was announced with, the rate in force into it and whether that rate is too old
  (`fx.STALE_AFTER`). An account that was not announced is not found, never INR by default.
- **Events in**: `POST /internal/v1/ledger/events` (`applyLedgerEvents`), from the service
  that owns each topic.
- **Storage** (`pg.py`, `migrations/`): PostgreSQL with forced row-level security,
  append-only triggers on trades and entries, and a balance check at commit. `store.py`
  has the in-memory store used in development.

Not built yet: exchange holidays in settlement dates, the optional same-day (T+0) equity cycle, mergers and other corporate actions, a currency rate feed, deposits and
withdrawals beyond the paper opening balance, reading a real broker's statement file,
PDF reports, publishing the outbox to the bus.

**Figures that may not be passed on.** Some price providers allow their prices inside the
workspace that receives them and forbid showing them, or anything worked out from them, to
anyone else (decision record 0015; CoinDCX is the first). The market data service marks such
an instrument `EXCHANGE_PUBLIC_INTERNAL`. The ledger keeps the provider's code on each trade
and position of such an instrument (`price_source`), and every report file (CSV header line
`# Sharing:`, JSON `sharing_notice`), report record, position, portfolio, ledger entry and
settlement date (each item, and the page that lists them) that contains
such a figure carries the line "Contains figures derived from CoinDCX prices. Not for
sharing." from `aadhi_sdk.sharing`. A report of a period with no such row carries no line.
The line is a label; it does not stop a person copying a figure.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL URL for role `svc_ledger`. Required in production. A secret: on the server it is the file named by `AADHI_DATABASE_URL_FILE`. `AADHI_LEDGER_DATABASE_URL` is still accepted. |
| `AADHI_DATA_SERVICE_URL` | Base URL of the data service. Default `http://data:8000`. |
| `AADHI_TCA_URL` | Base URL of the cost analysis service, for the charges in a trade check-up. Default `http://tca:8000`. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | The control service and this service's credential, for the audit trail of journal notes. A secret: `AADHI_SERVICE_SECRET_FILE` on the server. Without them production refuses note changes; development keeps the local history only. |
| `AADHI_PASSPORT_URL` | The Passport service, which receives each reconciliation result. Without it, or without service credentials, results stay in the outbox. |
| `AADHI_EVENT_ROUTES` | Where the outbox relay delivers this service's events (ADR 0023). Without it, or without service credentials, events stay in the outbox. |
| `AADHI_LEDGER_COST_BASIS` | `FIFO` (default) or `AVERAGE`, for accounts the ledger has not seen yet. |
| `AADHI_AUTH_JWKS_URL`, `AADHI_AUTH_ISSUER` | Where to get the control service's public keys. Without them every request is answered 401. |

Apply migrations with `aadhi_ledger.pg.migrate(url)`.

## Run

```
make contracts
uv run uvicorn aadhi_ledger.main:app --reload --port 8000
uv run pytest services/ledger
```
