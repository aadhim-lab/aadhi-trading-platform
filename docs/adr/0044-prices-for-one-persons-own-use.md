# 0044. Prices for one person's own use reach one workspace with one person

Status: Accepted, 24 December 2026

## Context

ADR 0015 keeps an exchange's public prices behind the scope `marketdata:exchange-internal`,
because the exchange's terms do not let us show them, or anything derived from them, to other
people. It says that the control service grants the scope, but nothing did. The owner asked for
these prices in their own simulation.

## Decision

- **Nobody has the scope by default.** The platform operator allows it for one workspace, on the
  server: `operator.sh allow-own-use-prices --email <person>`, and takes it back with
  `withdraw-own-use-prices`. No API does either. Both are in that workspace's audit trail.
- **The workspace has one person, and stays that way.** The command refuses a workspace with a
  second person or an open invitation. Afterwards nobody can be invited to it, also when the
  permission has been withdrawn, because its simulated trades, reports and Passport records were
  made with these prices and cannot be taken out again.
- As a second line, every token is given the scope only while there is exactly one person.
- Tokens already issued keep the scope until they end: ten minutes for a person, five for a
  service.
- It carries simulated trading only. No venue that takes real orders is involved.

## Consequences

- The owner's colleagues need another workspace, which does not see these prices.
- An export that the owner downloads and passes on is outside what the platform can prevent.
- The feed itself has its own switch in the data service, which stays off until the check against
  the exchange has passed from the server.
- This is our reading of the exchange's terms, not legal advice, and it is not a licence to show
  the prices to customers. That needs a data licence (V3-07.01).
