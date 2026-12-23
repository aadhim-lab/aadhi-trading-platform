# 0027. Live updates are hints, sent by the control service

Status: Accepted, 23 December 2026

## Context

Orders, fills, limits and alerts change while an app is open. Polling every list is slow and
wasteful. The first sketch of the contract had snapshots, sequenced deltas and a resync per
topic, which would need every service to serve its data twice, once with its own copy of the
permission checks.

## Decision

- **A hint, never data.** One WebSocket, `/v1/stream`, says which topic changed (`orders`,
  `fills`, `portfolio`, `risk`, `bots`, `alerts`) and for which account. The app fetches the list
  again through the API, so permissions and numbers have one source. `READY` after every
  connect, and after any interruption on our side, means "fetch everything"; this replaces
  sequences and resync.
- **The control service sends them.** It knows sessions and account assignments, and already
  receives most of the events for alerts (ADR 0026). The same intake, in the same
  transaction, makes the alerts and the hints. Hints travel through PostgreSQL `NOTIFY`: they
  leave only when the transaction commits and reach every process that holds connections.
- **A one-time ticket opens it.** A browser cannot send a token with a WebSocket, and a token in
  an address ends up in logs. The app asks for a ticket with its normal sign-in and uses it
  once within 30 seconds. A page from another address is refused by its `Origin`.
- **The connection follows the session.** Database triggers announce an ended session and a
  changed account assignment, so signing out closes it at once. Everything is read again at
  every heartbeat (20 seconds), which catches a disabled person or workspace.
- **Bounded.** Ten connections a person, one pending hint per topic and account, and a client
  that does not read for ten seconds is dropped.

## Consequences

- The edge routes `/v1/stream` on both addresses straight to the control service, past the web
  server. It leaves the ticket out of its log. The service's own server log shows it, already
  spent.
- A deployment closes every connection. Apps connect again after a short random pause and get
  `READY`.
- A hint tells a person that something happened in an account they may already list, and
  nothing more.
- Live prices are not covered. They change too often for "fetch again", and showing them
  depends on each provider's terms.
