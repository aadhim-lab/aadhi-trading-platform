# 0049. Connectors and legal rules that end

Status: Accepted, 25 December 2026

## Context

Version 3.0 (sections 14.3, 18 and 23.3; AT-15) asks that a connector or legal scope that has
expired or was suspended blocks new exposure on every client and through the API, while
cancelling and reconciliation stay available. Until now nothing had an end date and nothing
could be suspended. The eligibility table (ADR 0033) says what may be traded, but changing it
takes a release, and it also refuses the order that closes a position.

## Decision

- Risk keeps a register, `permits`: one record per connector (its venue, and `PAPER` for the
  simulated venue that takes every order) and per legal rule (a kind of market at generated or
  real prices). A record is in force, suspended, or past its end date. An order needs the
  record of its venue, of `PAPER` and of its market to be in force.
- **What is not on record permits nothing.** The migration records what the platform relies on
  today, with no end date, because nobody has given one. It confirms nothing legally.
- Two checks, `connector_in_force` and `legal_rule_in_force`, refuse an order with
  `INELIGIBLE` unless it is part of the way out: it goes against the position and, with the
  account's other open orders on the same side, is no larger than it. This is stricter than
  the rule of ADR 0018, which lets a sale of 18 against 10 held open a short of 8. A halt is
  different again: it refuses every new order.
- The end date is compared with the clock at each decision, so nobody has to act on the day.
- The check is made again when the order is about to be sent, and an approval that depends on
  something no longer in force is withdrawn. Orders already resting that would add exposure are
  named to the order manager by `checkLossLimits`, and it cancels them. An order approved
  before risk kept its venue is held to every record on the register.
- Clients decide nothing: every order from the web, the phone, a bot or the API passes risk.
- The register is the platform's, not a tenant's. Only the operator changes it, with a command
  on the server, and no request can. Each change is a new version with who, why and on what
  evidence. Row-level security lets no version be changed or deleted, and a trigger refuses to
  empty the table. This holds against requests and mistakes, not against somebody who controls
  the risk service: its role owns the table.

## Consequences

- Opening a row of the eligibility table also needs its legal rule on record, by a migration or
  the operator's command. A test names the row that lacks one.
- `GET /v1/eligibility` still shows the table alone. People learn of a suspension from the
  order review and from the refusal, not from that list.
- Nobody is warned before an end date. Add a monitor before the first real contract is recorded.
- While something is not in force, changing the price of an order that closes a whole position
  is refused, because the old order still counts. Cancel it and place a new one.
- A bot stops when its order is refused for this reason, as for every ineligible order.
- Country is not part of a legal rule yet, for the reason given in ADR 0033.
- AT-15.05, the same with a real partner contract, needs a contract.
