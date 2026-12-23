# ledger service

Immutable double-entry ledger, positions, portfolio, P&L and report exports.

| | |
|---|---|
| Work package | WP-07 |
| Lane | Money |
| Contract | [`packages/contracts/openapi/ledger.yaml`](../../packages/contracts/openapi/ledger.yaml) |
| Database schema | `ledger` (own role `svc_ledger`; no other service reads or writes it) |
| Tables | accounts, inbox, trades, ledger_entries, trade_bookings, positions, reconciliation_cases, event_sequences, outbox, reports, journal_notes, journal_note_revisions |
| Events it produces | ledger.posted/v1, reconcile.exception/v1 |
| Events it takes | import.trade/v1, import.applied/v1, trade.fill/v1, account.opened/v1 |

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
- **Journal notes** (`journal.py`, V3-29.06): `listJournalNotes`, `createJournalNote`,
  `getJournalNote`, `updateJournalNote`, `deleteJournalNote`. A note belongs to an account
  and may point at one trade (a paper fill or an imported trade), an order or an
  instrument. Anyone who holds the account reads it; only its author changes or removes
  it, and only from its current version (`If-Match`). Every change writes a revision that
  cannot be altered and a record in the control service's audit trail, which holds a hash
  of the text and not the text. If the audit trail cannot record the change, the change
  does not happen (503). Notes are for people: every service token is refused, the text
  is stored as plain text, and nothing in the platform passes it to an AI model.
- **Events in**: `POST /internal/v1/ledger/events` (`applyLedgerEvents`), from the service
  that owns each topic.
- **Storage** (`pg.py`, `migrations/`): PostgreSQL with forced row-level security,
  append-only triggers on trades and entries, and a balance check at commit. `store.py`
  has the in-memory store used in development.

Not built yet: settlement dates, corporate actions, currency conversion, deposits and
withdrawals beyond the paper opening balance, reconciliation against a venue statement,
PDF reports, publishing the outbox to the bus.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL URL for role `svc_ledger`. Required in production. A secret: on the server it is the file named by `AADHI_DATABASE_URL_FILE`. `AADHI_LEDGER_DATABASE_URL` is still accepted. |
| `AADHI_DATA_SERVICE_URL` | Base URL of the data service. Default `http://data:8000`. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | The control service and this service's credential, for the audit trail of journal notes. A secret: `AADHI_SERVICE_SECRET_FILE` on the server. Without them production refuses note changes; development keeps the local history only. |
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
