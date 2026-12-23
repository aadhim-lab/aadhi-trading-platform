# 0023. Outbox relay and direct delivery of events for the beta

Status: Accepted, 23 December 2026

## Context

ADR 0007 says a service writes its events to an outbox table in the same transaction as the
change and publishes from there, and ADR 0004 names Redpanda as the event bus. Until now
nothing published an outbox, so the ledger never heard of a fill or an import. Each outbox
is tenant data under forced row-level security, and a relay has no tenant. The services'
outbox tables also differ in their key and ordering columns. No broker runs in the pipeline,
and a requirement is closed only by a test (rule 10).

## Decision

- **One shared relay**, `aadhi_sdk.outbox.OutboxRelay`. It sends rows in the order written,
  marks a row only after delivery was confirmed (at least once), holds back later events of
  the same partition key when one fails, and locks rows so several relays can run together.
  `OutboxTable` names a service's key and ordering columns.
- **Access is explicit and narrow.** A service adds `RELAY_ACCESS_SQL` in a migration. With
  the transaction setting `app.outbox_relay` on, a transaction may read outbox rows of every
  tenant and set `published_at` once; a trigger refuses any other change. The setting opens
  no other table. Only the relay turns it on.
- **For the beta the bus is direct delivery.** `HttpDelivery` posts `{"events": [envelope]}`
  to the intake endpoint of each service subscribed to the topic, with the sending
  service's own token for the event's tenant. Routes are configuration
  (`AADHI_EVENT_ROUTES`, topic to URLs). An intake must be idempotent by `event_id` and
  must check that the caller owns the topic (`aadhi_sdk.tokens.require_service`).
- A relay sends only topics that have a route. Other events stay in the outbox.
- A service wires it with `attach_relay(app, relay_from_env(service, database, table=...))`.
  Without routes or service credentials no relay runs and events wait; none is lost.

## Consequences

- Events reach their consumers now, with ordering per key and no broker to operate.
- Delivery is one request per event and per subscriber. That is enough for the beta's
  volume; batching per tenant can be added inside `HttpDelivery` without changing callers.
- There is no replay of old events for a new consumer and no fan-out without configuration.
  When that is needed, a broker publisher replaces `HttpDelivery` behind the same
  `Publisher` interface; events already marked published will not be sent to it again, so
  the switch needs a decision on back-filling.
- Each producing service needs its own secret in the control service and a migration with
  the access block.
