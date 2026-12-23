# 0030. Usage is counted from events

Status: Accepted, 23 December 2026

## Context

Version 3.0 (section 6.1) asks for metering per workspace, so that costs, quotas and later plans
rest on real numbers. Plans and prices are commercial decisions nobody has made yet.

## Decision

- The control service counts events it receives anyway: risk decisions, fills, finished backtests
  and booked imports, per workspace, meter and UTC day. Each event counts once, however often it
  is delivered, in the same transaction as alerts and hints (ADR 0026, 0027).
- `GET /v1/usage` shows the counts to administrators and oversight roles of the workspace.
- The AI assistant meters its own tokens and spending, because its budget must be checked before
  a call and not after an event.

## Consequences

- Nothing is refused or charged because of a count. Quotas need plans first. Limits that protect
  the service exist where they matter: requests per address at the edge, orders in the risk
  engine.
- Price requests, storage and computing time are not metered.
- A count can lag by the delivery delay, normally under a second.
