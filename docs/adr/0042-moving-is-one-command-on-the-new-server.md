# 0042. Moving to another server is one command on the new server

Status: Accepted, 24 December 2026

## Context

The owner wants to be able to lift the platform and put it down elsewhere at any time. Until now
a move was a list of steps from the runbook for a lost server: a backup up to an hour old, keys
decrypted by hand on a laptop, a database restored by hand.

## Decision

`move.sh from <old server>`, started on the new server, does the whole move
(docs/runbooks/move-to-another-server.md).

- **The new server pulls.** The old one gives a permission that can only answer this script's
  requests, over SSH, for 24 hours. No key between servers stays behind.
- **The database is copied as files, not as a dump**, after everything that writes has stopped. The
  roles, their passwords and every setting are the same on both sides, and it takes less time.
  This needs the same database version and processor type on both sides. The version is the same
  because the same release runs. Our images exist for x86-64 only, so the processor is too.
- **The count of rows of every table is compared before the release starts.**
- **Any failure before that undoes itself**: the new server is emptied, the old one carries on.
- **Redis, Redpanda and the monitoring history are not brought along.** Redis is a cache, the bus
  carries nothing that the database does not hold (record 0023), and the history of the monitoring
  stays readable on the old server until it is erased.

## Consequences

- The time offline grows with the database, because it is copied while everything stands still.
  When that becomes too long, the same script can bring a full copy first and then only the change
  log (`ship-log.sh`).
- A move needs the old server to run. A lost server is still a recovery from a backup.
- Running the services on several servers at once is a different step and is not covered here.
