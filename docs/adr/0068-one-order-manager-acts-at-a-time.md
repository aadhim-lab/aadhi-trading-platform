# 0068. One order manager acts at a time

Status: Accepted

## Context

Version 3.0 sections 16.3 and 31 ask for a single active execution leader per account with a
fencing epoch, and for a failover that never sends or fills an order twice (V3-16.04, V3-17.10,
AT-10.03). ADR 0024 made every step of the order manager safe to repeat under a row lock. That is
enough for one process. With two, each has its own simulated venue in memory and both would fill the
same resting order. And a process that was only cut off or paused could wake up and go on.

## Decision

- **One lead for all accounts.** One process at a time looks after every account, which gives each
  account one leader. A lead per account would only be needed to share the work between processes.
- **The lead is one row in the order manager's own database** (`execution_leader`), held for ten
  seconds and renewed every two. The database's clock decides. Each takeover raises the epoch.
- **The database does the fencing.** Every transaction names its epoch, set in one place
  (`Leadership` through `Database.transaction_settings`). A trigger on orders, fills, follow-ups,
  bots and bot runs refuses a write under any other epoch than the current one. A takeover waits for
  writes that are under way, so nothing is stored after the new leader has read the orders.
- **Before an order goes to the venue** the process checks on its own clock that at least three
  seconds of its lead are left, and that the epoch is the one under which it stored the order. If
  not, the order is not sent and becomes `UNKNOWN`.
- **A new leader makes sure first.** It drops what it knew, marks submissions of unknown outcome,
  gives the venue the resting orders back, delivers what risk must know, enforces halts and asks the
  venue about unknown orders. Only then does it take new orders. Until then, and in a standby,
  submitting, replacing and running bots is refused with 503 and nothing is stored. Reading works.
- **An orderly stop hands over at once.** After a crash the next process waits until the lead has
  run out.

## Consequences

- After a crash there are up to about ten seconds in which no order is taken. A restart by a release
  has no such wait.
- An answer that was lost stays lost to the caller. The same request again, with the same client
  order ID, gives the same order.
- If the simulated venue was in the process that is gone, orders under way end as `REJECTED`: a
  fill that was never stored never happened.
- The beta server runs one order manager. A second one can run as a standby, but nothing yet sends
  requests to whichever leads. That belongs to the step to more than one server.
- **A real venue needs one more thing.** The three seconds must be more than a call to it can take,
  its adapter needs a hard time limit below them, and an order it does not know must not be settled as
  never sent before that limit has passed. This is part of the review before any real-money trading.
- The process measures its lead on a clock that goes on while the machine is suspended, so a paused
  virtual machine does not think that its lead still holds.
- A transaction without an epoch is let through, so that the release before this one still runs
  after going back to it. Nothing in the present release leaves it out.
- The database is still one. Losing it is covered by backups and the restore drill (AT-10.04), and
  a copy in another region is not built.
