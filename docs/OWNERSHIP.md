# Folder ownership

Up to seven threads build in this repository at once. Each folder has one owning work
package. Work in your own folders; to change someone else's, ask its owner or open a small
separate pull request that touches only that folder.

## Who owns what

| Folder | Owner | Lane | Notes |
|---|---|---|---|
| `services/control/` | WP-02 | Platform | Sign-in, MFA, tenants, roles, audit, brand endpoint |
| `services/data/` | WP-04, WP-06 | Data | Instruments, synthetic market, feeds, quality |
| `services/ingress/` | WP-05 | Data | File imports; signal gateway |
| `services/ledger/` | WP-07 | Money | Ledger, portfolio, P&L, exports |
| `services/tca/` | WP-08 | Money | Cost analysis |
| `services/passport/` | WP-09 | Decisions | Signer, verifier, export |
| `services/research/` | WP-10 (VORO), WP-14 (strategy SDK, builder, backtester) | Decisions, Trading | Two packages share it: WP-10 owns `voro/`, WP-14 owns `strategy/` and `backtest/` inside the package |
| `services/replay/` | WP-11 | Decisions | No order access |
| `services/risk/` | WP-12 | Trading | Limits, reservations, mandates, kill switch |
| `services/oms/` | WP-13 (orders), WP-15 and WP-16 (bots) | Trading | WP-13 owns `orders/`, WP-15 and WP-16 own `bots/` inside the package |
| `services/assistant/` | WP-21 | Intelligence | AI gateway and agents. Reads as the caller; no order access, no service identity of its own ([ADR 0034](adr/0034-ai-gateway-and-agents.md)) |
| `adapters/paper/` | WP-13 | Trading | The only adapter that accepts orders |
| `adapters/coindcx/` | WP-06 | Data | Prices only |
| `adapters/upstox/` | WP-06 | Data | Prices only, with the owner's own token |
| `adapters/zerodha/` | WP-05 | Data | File formats only |
| `apps/web/` | WP-17 | Clients | Next.js |
| `apps/mobile/` | WP-18 | Clients | Flutter |
| `packages/contracts/openapi/<service>.yaml` | The service's owner | | One file per service: its paths, schemas and events |
| `packages/contracts/openapi/common.yaml`, `_base.yaml`, `packages/contracts/scripts/` | WP-01 (shared) | Start | Change by a small separate pull request, described in its title |
| `packages/sdk/` | WP-01 (shared) | Start | Same rule as above |
| `packages/brand/` | WP-00 (shared) | Start | Name, logo, colours, domain |
| `platform/` | WP-03, WP-20 | Platform, Quality | Server, deployment, backups, monitoring |
| `tests/acceptance/` | WP-19, with the package that builds the behaviour | Quality | One folder per acceptance group |
| `tests/guards/` | WP-00 (shared) | Start | Change only with a decision record |
| `tools/` | WP-19 | Quality | Repository tooling; `tools/evidence` links test results to the tracker |
| `docs/adr/` | Whoever makes the decision | | Next free number; never edit an accepted record, supersede it |
| `docs/runbooks/` | WP-03, WP-20 | | |
| `docs/tracker/` | WP-19 | Quality | Export of the requirement tracker |
| `.github/` | WP-00, then WP-03 and WP-19 | | Pipeline |

## Shared files that every thread touches

These are the only places where two threads edit the same file. Keep each change to one
line where possible so merges stay trivial.

| File | When you touch it | How |
|---|---|---|
| `pnpm-workspace.yaml` | Adding a JavaScript package | Add one line |
| `packages/sdk/python/src/aadhi_sdk/ids.py` (`PREFIXES`) | Adding an entity | Add one entry; prefixes must stay unique |
| `packages/sdk/python/src/aadhi_sdk/money.py` (`CURRENCY_EXPONENTS`) and its TypeScript and Dart twins | Adding a currency | Add it in all three |
| `uv.lock`, `pnpm-lock.yaml` | Adding a dependency | Regenerate; on conflict, take the base branch's file and regenerate |
| `.github/workflows/ci.yml` | Adding a job | Add a job; do not restructure existing ones |

New Python services and adapters are picked up automatically (`services/*`, `adapters/*`),
but adding or removing one is an architecture change and needs a decision record.

## Database ownership

Each service owns one PostgreSQL schema named after it and connects with its own role
(`svc_<service>`). No service reads or writes another service's tables. Data crosses
service boundaries only through the API and through events. Migrations live in
`services/<service>/migrations/` and are owned by that service.

## Event ownership

Only the owning service may produce a topic; `aadhi_sdk.events.new_event` refuses anyone
else. The owner of each topic is in its service's contract file under `x-events`.

## Branches and pull requests

- One branch and one pull request per thread. Keep pull requests small and inside your folders.
- A pull request that changes a shared contract file says so in its title, because every
  service and client regenerates from it.
- Never commit generated code, secrets, or a skipped or disabled test.
