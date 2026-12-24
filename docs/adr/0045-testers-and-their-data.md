# 0045. Testers have a workspace each, agree to a notice, and can be removed with their data

Status: Accepted, 24 December 2026

## Context

The owner wants to invite people they know to the closed beta. Each tester must see only their own
data, must know that nothing is real, and must be able to leave. The audit trail, the ledger and
the Passport refuse every deletion by design.

## Decision

- **One command invites them all.** `operator.sh invite-testers <email>...` makes a personal
  workspace for each person and prints one private link each. The platform sends no email. A link
  works once, for seven days, and the command never invites somebody who has an account.
- **A tester reads and agrees to a notice before they join.** The text has one source,
  `aadhi_control.beta_notice`, for the web and the phone. A tester's invitation is refused without
  the current version, and the version they agreed to is in their audit trail. The text is public:
  a person reads it before they have an account.
- **One command removes a person and all their rows.** `remove-person.sh <email>` works on a
  personal workspace only, as the database administrator on the server. It is the one exception to
  "append-only": the services themselves still cannot delete a record. That is acceptable because
  the trading was simulated, and because the records of one workspace are chained on their own, so
  nobody else's chain changes. It must not be used once a workspace holds real trades.
- The list of removed workspaces keeps IDs only, for 60 days, so that a restored backup can be
  cleaned again with `--again`.

## Consequences

- Backups made before a removal still hold the person until those are deleted: after 14 days on
  the server, and after 35 days in a second location.
- The notice is our own plain text. A lawyer should read it, and the platform's handling of
  personal data, before the beta is opened beyond people the owner knows.
- Testers see generated prices only. An exchange's prices need the permission of ADR 0044, which
  is not for testers.
