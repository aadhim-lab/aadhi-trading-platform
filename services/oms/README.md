# oms service

Order manager with the full order lifecycle against the paper venue, and the server-side bot runtime.

| | |
|---|---|
| Work package | WP-13, WP-15, WP-16 |
| Lane | Trading |
| Contract | [`packages/contracts/openapi/oms.yaml`](../../packages/contracts/openapi/oms.yaml) |
| Database schema | `oms` (own role `svc_oms`; no other service reads or writes it) |
| Tables it owns | orders, fills, follow_ups, outbox (built); bots, bot_runs (to come) |
| Events it produces | order.state/v1, trade.fill/v1, bot.state/v1 |
| Events it consumes | signal.intent/v1, risk.halt/v1, market.quote/v1 |

## Failure behaviour

Every intent passes risk before the paper venue. An ambiguous submission becomes UNKNOWN and is reconciled, never resent. Bots run on the server whether or not any app is open.

## Status

Orders are built (WP-13, ADR 0024): preview, submit, list, get, cancel and replace, with the
whole lifecycle against the simulated venue. Bots (WP-15, WP-16) are not built yet;
`make conformance` lists their operations.

- `orders/core.py` is the order logic, `orders/api.py` the endpoints, `orders/worker.py` the
  background pass (venue matching, unknown orders, halts, follow-ups), `orders/ports.py` the
  calls to risk, the Passport and the data service.
- `aadhi_oms.testing.OmsHarness` runs the order manager, the risk service and the Passport
  together for tests. `tests/acceptance/AT-05` and `AT-06` use it.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` (or `_FILE`) | PostgreSQL as `svc_oms`. Without it every endpoint answers 503. |
| `AADHI_AUTH_JWKS_URL` | The control service's key set. Without it every endpoint answers 401. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | How the order manager gets its own service token. |
| `AADHI_RISK_URL`, `AADHI_PASSPORT_URL`, `AADHI_DATA_SERVICE_URL` | Without any one of them every order is refused. |
| `AADHI_EVENT_ROUTES` | Where the shared relay delivers `order.state/v1` and `trade.fill/v1`. |

Tables are in `migrations/`; apply them with `python -m aadhi_sdk.db migrate oms` or the
deployment's migrate step.

## Run

```
make contracts
uv run uvicorn aadhi_oms.main:app --reload --port 8000
uv run pytest services/oms
```
