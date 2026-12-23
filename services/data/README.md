# data service

Instrument master, synthetic market generator, price feeds through adapters, and data quality checks.

| | |
|---|---|
| Work package | WP-04, WP-06 |
| Lane | Data |
| Contract | [`packages/contracts/openapi/data.yaml`](../../packages/contracts/openapi/data.yaml) |
| Database schema | `data` (own role `svc_data`; no other service reads or writes it) |
| Tables | None in the beta ([ADR 0012](../../docs/adr/0012-market-data-sources-and-the-synthetic-market.md)) |
| Events it produces | market.quote/v1, market.quality/v1 |
| Events it consumes | (none) |

## Failure behaviour

Marks quotes stale instead of hiding them. Stale or missing prices block new orders downstream.

## Status

Built (WP-04): all four contract operations.

- **Instrument master** (`instruments.py`, `seed/instruments.json`, `calendars.py`): 63
  instruments with tick, lot, minimum quantity, currency, calendar and ISIN. Search by symbol
  prefix, name or ISIN, with paging.
- **Synthetic market** (`synthetic/`): deterministic candles (1m, 5m, 15m, 1h, 1d) and
  per-second quotes for the 15 instruments on venue `SIM`, from 3 January 2022 to now.
  Session hours for equities, 24x7 for crypto. Never returns the future.
- **Data quality** (`quality.py`): gap, out-of-order, stale, crossed book, outlier and
  reconnect checks. Bad quotes are quarantined; stale quotes are served marked.
- **Entitlement** (`entitlements.py`): exchange prices only for callers with the scope
  `marketdata:exchange-internal`.
- **Fault injection** (`synthetic/faults.py`): `FaultyFeed` for the AT-03 cases.

Not built yet: the message-bus sink (events go to an in-memory sink until the platform bus
exists), NSE and BSE holiday lists, corporate actions, and the full NSE and BSE symbol list
(23 large caps and one ETF per exchange are seeded).

## Using it from another service

```
GET /v1/markets/instruments?venue=SIM
GET /v1/markets/quotes?instrument_ids=ins_...,ins_...
GET /v1/markets/candles?instrument_id=ins_...&interval=15m&from=...&to=...
```

Check `stale` on every quote: a stale quote must block a new order. Check `data_source`:
`SYNTHETIC` prices are made up and must be shown as simulated.

## Run

```
make contracts
uv run uvicorn aadhi_data.main:app --reload --port 8000
uv run pytest services/data
```
