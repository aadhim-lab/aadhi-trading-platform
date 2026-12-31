# AADHI Quant AI

An AI trading, automation, research and trade-assurance platform: one backend for the web
app, the Android and iPhone apps and the enterprise API.

**New here and want to use it?** Read the [user guide](docs/user-guide.md): what the platform
does for you, how to start, and how to stop. The same guide is in the web and phone apps.

**Status: closed beta, in simulation.** **Live trading is disabled**: every order is simulated on
the paper venue until broker, exchange, regulatory, security and independent
risk-validation approvals exist. Nothing here is investment advice or a promise of returns.

## Layout

```
apps/web/                 Next.js web app                              (WP-17)
apps/mobile/              Flutter app for Android and iPhone           (WP-18)
services/control/         sign-in, tenants, roles, audit, brand        (WP-02)
services/data/            instruments, market data, quality checks     (WP-04, WP-06)
services/ingress/         file imports and mapping                     (WP-05)
services/ledger/          ledger, portfolio, P&L, reports              (WP-07)
services/tca/             transaction cost analysis                    (WP-08)
services/passport/        Trade Decision Passport: sign, verify, export (WP-09)
services/research/        strategy SDK, backtester, VORO               (WP-10, WP-14)
services/replay/          decision replay, no order access             (WP-11)
services/assistant/       AI gateway and agents, no order access       (WP-21)
services/risk/            limits, reservations, kill switch            (WP-12)
services/oms/             order manager and bot runtime                (WP-13, WP-15, WP-16)
adapters/paper/           simulated venue (the only one that takes orders)
adapters/coindcx/         prices only
adapters/upstox/          prices only, with the owner's own token
adapters/zerodha/         file formats only
packages/contracts/       API and event contracts; generated Python, TypeScript and Dart
packages/sdk/             exact money, IDs, hashing, events, service factory
packages/brand/           name, logo, colours, domain
platform/                 local infrastructure, container recipe; deployment later (WP-03)
tests/acceptance/         one folder per acceptance-test group AT-01 to AT-32
tests/guards/             rules no work package may break
docs/adr/                 decision records
docs/tracker/             all 447 requirements and 32 acceptance groups
```

## Getting started

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22, pnpm 10 and Java 17+ (for the
Dart client generator). Dart or Flutter is needed only for the mobile checks.

```
make bootstrap     # install dependencies, generate contract code
make check         # contract check, lint, type-check, tests
make test-dart     # Dart money tests and analysis of the generated mobile client
make conformance   # contract operations built per service
make dev-up        # local PostgreSQL, Redis and Redpanda (needs Docker)
```

## Read next

- [CLAUDE.md](CLAUDE.md): the rules every build thread follows
- [docs/OWNERSHIP.md](docs/OWNERSHIP.md): who owns which folder
- [packages/contracts/README.md](packages/contracts/README.md): how the contracts work
- [docs/adr/](docs/adr/): why things are the way they are
- [docs/tracker/](docs/tracker/): requirement and acceptance tracking
