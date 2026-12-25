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
- **Only a personal workspace can have them.** Nobody can be invited to one, so its simulated
  trades, reports and Passport records, which are made with these prices, are never shown to a
  second person, also not after the permission is withdrawn.
- As a second line, every token is given the scope only while there is exactly one person.
- Tokens already issued keep the scope until they end: ten minutes for a person, five for a
  service.
- It carries simulated trading only. No venue that takes real orders is involved.

- An organization with one person, whose first person is only an administrator and does not trade,
  becomes a personal workspace with `operator.sh make-personal --email <person>`. The person keeps
  their sign-in. A person belongs to one workspace, so this is simpler than a second sign-in.

## Consequences

- The owner's colleagues need another workspace, which does not see these prices.
- An export that the owner downloads and passes on is outside what the platform can prevent.
- The feed itself has its own switch in the data service. It was off until the check against the
  exchange had passed from the server (24 December 2026) and the services' answers with such
  prices, and with orders, ledger entries and reports made from them, carried the line that they
  are not for sharing. It is on since. It shows the prices to nobody: the scope above does. The
  screens for quotes, charts and price alerts still have to show the line, and on the phone also
  a guided start and a strategy test (record 0053).
- This is our reading of the exchange's terms, not legal advice, and it is not a licence to show
  the prices to customers. That needs a data licence (V3-07.01).
