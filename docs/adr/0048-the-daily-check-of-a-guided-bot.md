# 0048. A guided bot is checked daily, and research only says when its reasons end

Status: Accepted

## Context

A guided start (record 0047) suggests a strategy for two reasons: its walk-forward test
passed the research gate, and its largest fall in that test stayed within the loss the person
accepts. The person then starts a bot and leaves. Markets change, and the reasons can end
while the bot keeps running. Somebody has to notice, and the person asked not to have to.

Three things must not happen on the way. Research must not gain a right to control a bot.
A repeat of the test must not count as a further attempt at tuning the strategy, or serve
as evidence for an approval. And a check that could not be made must not be read as a
verdict either way.

## Decision

- **The person registers the bot.** After starting the bot the client calls
  `POST /v1/guided-start/plans/{id}/watch` with the candidate and the bot. Only the plan's
  author may, for the suggested candidate or the practice candidate, and a plan has one bot.
- **The same test, once a day.** A checker in the research service repeats the plan's own
  backtest on the newest prices through the backtest service's monitoring run (same version,
  instruments, folds, seed, cost model and length of period). The run is stored nowhere, so
  it is no attempt and no evidence. Nobody is signed in, so prices are read with the research
  service's own identity, and the data service decides what that identity may see.
- **The same two checks.** The reasons end when the repeat no longer passes the research
  gate, or its largest fall out of sample is above the accepted loss. Returns are not looked
  at. The bot's own loss is not looked at either: that is the mandate's loss limit, which
  the risk service enforces and which fails closed.
- **One event, no control.** When the reasons end, the plan's new state and the event
  `guided.reasons_ended/v1` are stored in one transaction, once. The event names the bot,
  the strategy version, its hash, a reason code and a plain sentence. The bots runtime
  consumes it and stops the bot as it does for a suspended version: halted, resting orders
  cancelled, the position kept, and only a person starts it again. A plan whose reasons
  ended is not checked again, so a bot a person restarted is not halted a second time.
- **No verdict is no reason.** If the repeat cannot be run, for example because the research
  service may not read the prices, the check is recorded as not made, nothing is published
  and the next day tries again.
- **A practice run is not watched.** Its rules never passed, so there are no reasons that
  could end. The plan says so.
- **Nothing is replaced.** A new strategy needs a new guided start and the person's own
  confirmation.

## Consequences

- The daily check is advice on top of the hard limits and is described that way on every
  screen. An event can be late or lost; the mandate's loss limit, the risk checks and the
  halts are what stop a bot in any case.
- On prices the research service's identity may not read, such as an exchange's prices
  licensed for one person's own use, a bot is never checked. The plan shows that the check
  could not be made.
- The checker has no tenant. It may read which plans are due (`worker_read` on
  `guided_starts`) and nothing else; every check runs inside the plan's tenant.
