# data service

Instrument master, synthetic market generator, price feeds through adapters, and data quality checks.

| | |
|---|---|
| `AADHI_AUTH_JWKS_URL` | Key set of the control service, used to verify sign-in tokens. Without it every request answers 401. `AADHI_AUTH_ISSUER` overrides the expected issuer. |
| Work package | WP-04, WP-06 |
| Lane | Data |
| Contract | [`packages/contracts/openapi/data.yaml`](../../packages/contracts/openapi/data.yaml) |
| Database schema | `data` (own role `svc_data`; no other service reads or writes it) |
| Tables | None in the beta ([ADR 0015](../../docs/adr/0015-market-data-sources-and-the-synthetic-market.md)) |
| Events it produces | market.quote/v1, market.quality/v1 |
| Events it consumes | (none) |

## Failure behaviour

Marks quotes stale instead of hiding them. Stale or missing prices block new orders downstream.

## Status

Built (WP-04 and decision record 0016): all 21 contract operations. WP-06: the CoinDCX price feed.

- **Instrument master** (`instruments.py`, `seed/instruments.json`; trading calendars are in `aadhi_sdk.calendars`): 69
  instruments with tick, lot, minimum quantity, currency, calendar and ISIN. Search by symbol
  prefix, name or ISIN, with paging.
- **Synthetic market** (`synthetic/`): deterministic candles (1m, 5m, 15m, 1h, 1d) and
  per-second quotes for the 16 instruments on venue `SIM`, from 3 January 2022 to now.
  Session hours for equities, 24x7 for crypto. Never returns the future.
- **Data quality** (`quality.py`): gap, out-of-order, stale, crossed book, outlier and
  reconnect checks. Bad quotes are quarantined; stale quotes are served marked.
  Where a second source is set up, the two are compared: a difference of more than 1%
  marks the instrument `disputed` and `stale`, which blocks new orders, until they agree
  three times in a row. No connector has a second source in the beta (decision record 0039).
- **Entitlement** (`entitlements.py`): exchange prices only for callers with the scope
  `marketdata:exchange-internal`.
- **Whose price it is** (`provenance.py`): instruments, quotes, charts and settlement prices
  carry `price_source` (provider, venue, kind of source, `OPEN` or `NOT_FOR_SHARING`) and
  `sharing_notice`, the line that must stay with them wherever they are shown or exported.
  A price alert carries the line too. The line is absent when the prices may be shared.
  Other services copy the source into their records and never work it out themselves.
- **Registered instruments** (`registry.py`, `migrations/`): `POST /v1/markets/instruments`
  records an NSE or BSE security named in a user's own tradebook, by venue and ISIN, for
  that user's tenant only. The result is marked `provisional`, has no price and is hidden
  from every other tenant. See decision record 0016.
- **Exchange prices** (`adapters/coindcx`): CoinDCX public quotes and candles for six
  markets on venue `COINDCX`. Off unless `AADHI_DATA_COINDCX_ENABLED=true`, and served only
  to callers holding the internal scope. If the exchange is down its quotes go stale and
  the simulated market is unaffected.
- **Price gap watch** (`gap_watch.py`): `GET /v1/markets/price-gap-watch`. About once a minute it
  compares every way to buy a coin and sell it again on CoinDCX, in rupees and through USDT, after
  costs. A way that shows enough twice in a row is picked, and judged on later days only. It places
  no order, and only callers holding the internal scope see it. See decision record 0095.
- **Connector capabilities** (`connectors.py`): `GET /v1/markets/connectors` lists what each
  connector supports: asset classes, quotes, candle intervals, and whether it is available,
  internal only, reference only or off. The server enforces the same table. A request for
  an asset class or interval a connector did not declare is refused with
  `UNSUPPORTED_OPERATION` before the connector is called.
- **Watchlists** (`personal.py`, `personal_store.py`): a person's own ordered lists of
  instruments, changed with `If-Match` versions.
- **Price alerts**: `ABOVE` or `BELOW` a level, checked on the server every few seconds
  against fresh quotes only, never a stale price or a closed market. An alert fires once,
  writes `market.alert.triggered/v1` to the outbox and waits to be re-armed. It informs
  only. See decision record 0028. An alert on exchange prices waits, without a request to
  the exchange, while its workspace has no permission to see them; the permission is read
  from the token the control service issues for that workspace, so a withdrawal is noticed
  within about four minutes. If that cannot be read, the alert waits.
- **Corporate actions** (`corporate_actions.py`, `seed/corporate_actions.json`): the
  simulated market's dividend schedule, and splits, bonus issues and dividends that people
  record from their own statements for NSE and BSE securities. The effect on shares is an
  exact fraction. The ledger applies it; this service only states it. See decision record
  0029.
- **Headlines** (`listNews`): for a real listed share or coin, recent headlines as links to
  the publishers, found by the GDELT Project and shown with its citation. No article text,
  no images, nothing from an exchange or broker site, nothing for simulated instruments.
  Off unless `AADHI_DATA_NEWS_ENABLED=true`. See decision record 0031.
- **Adjusted price history** (`adjustment.py`): `getCandles` and `getCandleSeries` answer the
  price as traded by default. With `adjustment=SPLITS`, history before each split or bonus
  issue is restated in today's shares by the exact factor on the record, and the answer
  names the actions it was built on. Nothing stored changes. `SIMRETAIL` is the simulated
  share that has a split and a bonus issue to show it on. See decision record 0040.
- **Charts side by side** (`getCandleSeries`): candles of up to eight instruments on one
  shared time axis. A long range is cut at the same moment for every series.
- **Fault injection** (`synthetic/faults.py`): `FaultyFeed` for the AT-03 cases.

Not built yet: the message-bus sink (events go to an in-memory sink until the platform bus
exists), NSE and BSE holiday lists, exchange-sourced corporate actions, and a licensed NSE and BSE
reference list (23 large caps and one ETF per exchange are seeded; everything else is
registered from the user's own records).

## Using it from another service

```
GET /v1/markets/instruments?venue=SIM
GET /v1/markets/quotes?instrument_ids=ins_...,ins_...
GET /v1/markets/candles?instrument_id=ins_...&interval=15m&from=...&to=...
```

Check `stale` on every quote: a stale quote must block a new order. Check `data_source`:
`SYNTHETIC` prices are made up and must be shown as simulated.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATA_COINDCX_ENABLED` | `true` switches on the CoinDCX price feed for internal testers. Off by default. |
| `AADHI_DATA_PRICE_GAP_WATCH_ENABLED` | `true` switches on the watch on price gaps. It needs the CoinDCX feed. Off by default. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | How this service asks which prices a workspace may see when it checks price alerts. Without them alerts on exchange prices wait. |
| `AADHI_EVENT_ROUTES` | Where the outbox relay delivers alert events (decision record 0023). Without it events wait in the outbox. |
| `AADHI_DATABASE_URL` | PostgreSQL for registered instruments, watchlists, price alerts and the outbox. Without it, development keeps them in memory and production refuses registration with 503 while prices keep working. |

## Run

```
make contracts
uv run uvicorn aadhi_data.main:app --reload --port 8000
uv run pytest services/data
```
