# 0036. A folder is its own list

Status: Accepted, 24 December 2026

## Context

Several threads build at once and merge many times a day. Three files were edited by nearly
every pull request, always on the same lines: the table of decision records, the acceptance
platform (`tests/acceptance/_platform.py`) and the lists of operations in the isolation tests
(`AT-01`). Each merge put the other open pull requests in conflict, and each repair cost a
full run of the checks.

## Decision

Where every service or record needs an entry, the entry is a file of its own and the folder
is read. Nobody edits a common list.

- Decision records: the folder is the index. `make decisions` prints it.
- `tests/acceptance/services/`: one file per service, saying how its application is started.
- `tests/acceptance/walks/`: one file per area. It uses the area's operations once, and names
  the rules the isolation tests apply to them, beside the requests they are about.

What was checked before is checked the same way. An operation that no walk uses still fails
the isolation tests, and an operation is still open to every role only when it is named.

## Consequences

- A new service or area adds a file. Two pull requests meet only when they change the same
  area, which is a conflict worth reading.
- Walks depend on each other: later ones use the account, the orders and the market that
  earlier ones left. `order` in each file says when it runs.
- A number for a decision record can still be taken twice in two open pull requests. The
  guard then fails in the second one, and it takes the next number.
