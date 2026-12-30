# ingress service

Read-only file imports with preview, duplicate detection and mapping review, and the gateway for signed signals from outside.

| | |
|---|---|
| `AADHI_AUTH_JWKS_URL` | Key set of the control service, used to verify sign-in tokens. Without it every request answers 401. `AADHI_AUTH_ISSUER` overrides the expected issuer. |
| Work package | WP-05 |
| Lane | Data |
| Contract | [`packages/contracts/openapi/ingress.yaml`](../../packages/contracts/openapi/ingress.yaml) |
| Database schema | `ingress` (own role `svc_ingress`; no other service reads or writes it) |
| Tables | imports, upload_sessions, import_rows, trades, row_trades, idempotency_keys, event_sequences, outbox, signal_sources, signal_keys, signal_addresses, signals |
| Events it produces | import.applied/v1, import.trade/v1, signal.ingested/v1, signal.rejected/v1 |
| Events it consumes | (none) |

## Failure behaviour

Imports and signals are untrusted input and never create orders. A failed parse changes nothing. A signal that cannot be assessed stays received, and the same message sent again goes on from there.

## Status

Built (WP-05): `createUploadSession`, `readImportColumns`, `createImport`, `getImport`, `confirmImport`, and the signal gateway.

- **Upload and preview** (`service.py`): parses the file, matches instruments through the
  data service, and stores a preview with counts of new, duplicate, amended, unrecognised
  and invalid rows. Nothing counts until the import is confirmed.
- **Upload session**: a file can be announced first with its size and SHA-256. The token allows
  one upload of that file for 15 minutes; a file that arrived otherwise is refused. Both apps do
  this. An upload without a token is still taken.
- **Mapping** (`resolver.py`): a row with an ISIN maps to the instrument for that exchange
  and ISIN. If the data service does not hold it yet, it is registered for this tenant from
  the file (decision record 0016). A row without an ISIN maps only by exact symbol.
- **Any broker** (`anyfile.py`, [ADR 0058](../../docs/adr/0058-a-trade-file-of-any-broker.md)): the
  columns of a CSV or XLSX are read and suggested, a person's `ImportMapping` is applied as it
  stands and kept with the import, and a corrected mapping corrects the trades. A row is
  recognised by its own text, and in another file by its trade number.
- **Confirm**: records trades and writes `import.trade/v1` and `import.applied/v1` to the
  outbox in one transaction. The same file twice changes nothing. A changed row is appended
  as a correction that `supersedes` the earlier trade.
- **Storage** (`pg.py`, `migrations/`): PostgreSQL with `tenant_id` and forced row-level
  security on every table. `store.py` has the in-memory store used in development.
- **Limits**: 10 MB, 200,000 rows, capped cell length; workbooks with macros and
  decompression bombs are refused. The uploaded file itself is not kept, only its SHA-256,
  the normalised rows and their row numbers.

- **Signals from outside** (`signals/`, [ADR 0067](../../docs/adr/0067-signals-from-outside-are-signed-and-only-candidates.md),
  [guide for senders](../../docs/SIGNAL_GATEWAY.md)): a person registers a source with a public key
  and the most it may say. A signed message is checked for who, once, when and what, then VORO
  assesses it like the signal of a strategy here. It becomes a candidate at most. The package has
  no client for the order manager or the risk service.
- **Alerts of TradingView** (`signals/tradingview.py`, [ADR 0092](../../docs/adr/0092-alerts-of-tradingview-come-in-as-ideas.md)):
  TradingView cannot sign, so a source of that kind is known by a secret address. After that an
  alert goes through the same checks and the same assessment.

Not built yet: F&O symbols, prices in a currency other than rupees, and the charges in a file.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL URL for role `svc_ingress`. Required in production. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | Where the service gets its own token, and the audit trail. Without them no source can be registered and no signal is taken. |
| `AADHI_RESEARCH_URL` | Base URL of VORO. Default `http://research:8000`. |
| `AADHI_DATA_SERVICE_URL` | Base URL of the data service. Default `http://data:8000`. |

Apply migrations with `aadhi_sdk.db.migrate(url, service="ingress", directory=...)`.

## Run

```
make contracts
uv run uvicorn aadhi_ingress.main:app --reload --port 8000
uv run pytest services/ingress
```
