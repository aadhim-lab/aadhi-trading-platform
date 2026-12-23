# Decision records

One file per architecture decision, numbered in order. A record is short: the context, the
decision, and what follows from it. Accepted records are not edited; a later record
supersedes them and says so.

| No. | Decision |
|---|---|
| [0001](0001-monorepo-and-folder-ownership.md) | One repository, one owner per folder |
| [0002](0002-contract-first-generated-code-not-committed.md) | Contract first; generated code is not committed |
| [0003](0003-exact-money.md) | Money is exact: decimals with currency, strings on the wire |
| [0004](0004-technology-stack.md) | Technology stack for the beta |
| [0005](0005-tenancy-and-data-ownership.md) | Tenant from the token; one schema and role per service; row-level security |
| [0006](0006-live-trading-lock.md) | Live trading is locked off in code |
| [0007](0007-events-and-canonical-hashing.md) | One event envelope, owned topics, one canonical hash |
| [0008](0008-identifiers-time-and-idempotency.md) | Identifiers, time and idempotency |
| [0009](0009-ci-pipeline.md) | Pipeline: what runs on every pull request |
| [0010](0010-brand-in-one-place.md) | Brand in one configuration file |
| [0011](0011-acceptance-evidence.md) | Acceptance evidence: what a test run may claim |
| [0012](0012-sign-in-sessions-and-service-identity.md) | Sign-in, sessions, roles, audit trail and service identity |
| [0015](0015-market-data-sources-and-the-synthetic-market.md) | Market data sources and the synthetic market |
| [0016](0016-instruments-registered-from-a-users-own-records.md) | Instruments registered from a user's own records |
| [0017](0017-beta-server.md) | The beta server: one machine, prepared in the repository, deployed by a person |
| [0018](0018-risk-engine-reservations-and-halts.md) | Risk engine: pure rules, reservations under one lock, halts that persist |
| [0019](0019-strategies-as-data-backtest-realism-and-the-research-gate.md) | Strategies as data, backtest realism and the research gate |
| [0020](0020-ledger-booking-by-replay.md) | The ledger books by replaying trades, and never infers cash or prices |
| [0021](0021-cost-analysis-estimates-and-absences.md) | Cost analysis estimates charges from a labelled schedule, and leaves out what it cannot measure |
| [0023](0023-outbox-relay-and-direct-delivery.md) | Outbox relay and direct delivery of events for the beta |
| [0024](0024-order-manager-and-the-simulated-venue.md) | Order manager: risk first, a signed record, one send, and a simulated venue |
| [0025](0025-bots-run-strategy-versions-through-the-order-manager.md) | Bots run strategy versions through the order manager |
| [0026](0026-alerts-from-events-in-the-control-service.md) | Alerts are made from events, in the control service |
| [0027](0027-live-updates-as-hints.md) | Live updates are hints, sent by the control service |
| [0028](0028-watchlists-and-price-alerts.md) | Watchlists and price alerts |
| [0029](0029-corporate-actions.md) | Corporate actions |
| [0030](0030-usage-counted-from-events.md) | Usage is counted from events |
| [0031](0031-news-headlines-as-links.md) | News is headlines and links from a source whose terms allow them |
| [0033](0033-one-eligibility-table-refused-by-default.md) | One eligibility table, refused by default and marked unconfirmed |
| [0034](0034-ai-gateway-and-agents.md) | The AI gateway: agents without tools, answers that are checked, and no outside call without a key and a budget |

Template: copy the shape of any record. Status is `Accepted`, `Superseded by NNNN` or `Proposed`.
