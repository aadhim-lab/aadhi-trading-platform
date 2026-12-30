# Incidents: what to do when something goes wrong

One section per kind of incident named in Version 3.0 section 17. Each has the same four
parts: how you notice, what to do first, how to put it right, and how you know it is over.
Server alarms (disk, memory, database) are in [alerts.md](alerts.md).

**Always true during the beta:** every order is simulated, so no incident can lose real money.
Practise as if it could.

**Who does what.** One person leads the incident from start to finish and writes down each
step with its time. Anyone who may stop trading should do so first and ask later: a halt
costs little, and lifting one needs a named person, a note and a confirmed reconciliation.

**Stop trading.** In the app: Risk, then Emergency stop. It can cover an account, a strategy,
a bot or the whole workspace. New orders are refused at once and resting orders are
cancelled. A halt survives restarts and deployments.

On the server, to see the containers and read one service's log:

```
docker ps --filter label=com.docker.compose.project=aadhi-quant   # names of the containers
docker logs --tail 200 aadhi-quant-<service>-1                    # one service's log
```

## Broker or venue outage

- **Notice**: orders stay in `SUBMITTING` or `UNKNOWN`, an "outcome of an order is unknown"
  alert appears, or imports fail. In the beta the only venue is the simulated one, inside
  the order manager.
- **First**: stop trading for the accounts concerned. Do not send any order again by hand.
- **Put right**: read the `oms` log. If the service is not ready, treat it as "App or service
  failure". When the venue answers again, the order manager asks it about every open order by
  itself.
- **Over when**: no order is in `UNKNOWN`, the positions match the fills, and the halt has
  been lifted with a note.

## Uncertain order

- **Notice**: a critical alert "The outcome of an order is unknown". Risk keeps the money for
  that order reserved and refuses to lift a halt over it.
- **First**: leave the order alone. Never place it again: if the first one did go through,
  there would be two.
- **Put right**: the order manager keeps asking the venue. If the alert is still open after 10
  minutes, read the `oms` log for the order ID and check that `data` and `risk` are ready.
  Restarting `oms` is safe: an order in flight becomes `UNKNOWN` and is looked up, not resent.
- **Over when**: the alert is resolved, which happens only when the order reaches a known state.

## Stale market data

- **Notice**: prices are marked old, or orders are refused with "old market data". The risk
  engine refuses every order priced from an old quote; nothing trades on it.
- **First**: nothing needs stopping. Tell people why their orders are refused.
- **Put right**: read the `data` log. An exchange feed that is down recovers by itself when
  the exchange does. Never raise the freshness limit to get orders through.
- **Over when**: new quotes arrive, and a test order preview no longer reports an old price.

## Loss limit breached

- **Notice**: orders are refused with a risk limit, or the day's loss in Risk is past its limit.
- **First**: stop trading for the account. The limit already refuses orders that add risk; the
  halt also stops bots and cancels resting orders.
- **Put right**: a risk officer, not the trader, reviews the decisions behind the loss in the
  decision records. Check first that the loss is real: old prices, a wrong import or a
  corporate action can look like one. A limit is changed only by a risk officer and is recorded.
- **Over when**: the cause is written down and the risk officer has lifted the halt.

## Data leak or stolen access

- **Notice**: an unknown device under Settings, Sessions; an audit record nobody recognises; a
  leaked file, key or password; or someone reports it.
- **First**: cut off access. For one person: an administrator removes them, which signs them out
  everywhere, or they end the session themselves. For a server secret: follow
  [secrets.md](secrets.md) for that secret. If the server itself may be taken over, disconnect
  it from the network in your provider's console (its firewall: block everything in and out) and
  do not switch it off: memory and logs are evidence. The server's own firewall is not enough,
  because containers reach the network past it.
- **Put right**: check the audit trail (Settings, Audit, "check integrity") to see what was read or
  changed and that nothing was altered. Keep a copy of the logs before anything is restarted.
  Rebuild a server that was taken over from a backup made before that moment, with new secrets.
- **Tell people**: ask your lawyer the same day whom you must inform and by when. The deadlines
  in India can be hours, not days, and this document is not legal advice.
- **Over when**: the way in is closed, every secret it could reach is replaced, and the people
  concerned have been told.

## AI or research outage

- **Notice**: Opportunities stay empty or show "no trade", or `research` is not ready. Questions
  to the assistant fail, or `assistant` is not ready.
- **First**: nothing needs stopping. AI only proposes; without it there are no proposals and no
  explanations, and manual orders, limits and the emergency stop keep working.
- **Put right**: read the log of the service that is not ready: `research` for opportunities,
  `assistant` for questions. If the assistant answers but says records are missing, the service
  that holds those records is the one to look at. In the beta the assistant writes its answers
  from fixed rules and calls no outside model, so no AI provider can be the cause. Do not enter
  an idea by hand as if the system had made it.
- **Over when**: both are ready, a new opportunity shows complete evidence, and a question to the
  assistant is answered with its sources.

## Failover: the server is lost

- **Notice**: the site, the API and SSH are all unreachable, and your provider shows the machine
  stopped or gone.
- **First**: ask the provider whether it is coming back. If not within 30 minutes, rebuild.
- **Put right**: "Rebuild on a new server" in [backups.md](backups.md). There is one server in the
  beta and no standby, so this is a rebuild and not a switch.
- **Before trading again**: whatever happened after the last backup is missing. Orders and fills
  from that time are gone from our books, so halt every workspace before opening the site and
  compare with what people remember or exported.
- **Over when**: `status.sh` shows every service healthy, the newest decision and order are the
  expected ones, a backup of the new server has reached the second location, and halts are lifted.

## The server stopped and came back by itself

- **Notice**: every container has the same short age (`sudo platform/server/status.sh`), or the
  provider's panel shows the running time starting again.
- **First**: nothing by hand. The containers start by themselves, a submission that was under
  way becomes an uncertain order, and events that were not delivered are delivered again.
- **Put right**: five minutes later run `sudo platform/server/books.sh`. It reads only and says
  for each of its rules whether the records of all services agree. The last two lines can also
  come from a person's own import or statement, which the account's page then explains. Any
  other line with BROKEN that is still there after ten more minutes is a defect: halt trading
  and look into it, starting with [Uncertain order](#uncertain-order).
- **Over when**: every line says ok, and the cause of the stop is written down, also when the
  provider has to be asked for it.

## App or service failure

- **Notice**: a "not ready" alarm, errors in the app, or people reporting it.
- **First**: if it began right after a deployment, roll back:
  `sudo /opt/aadhi/repo/platform/server/rollback.sh`. If `risk` or `control` is the one that is
  down, no order is released until it is back; that is intended.
- **Put right**: `sudo /opt/aadhi/repo/platform/server/status.sh` names the service, then its log.
  A phone app that fails while the web app works is an app fault: people can use the web app.
- **Over when**: `status.sh` shows everything healthy and a test order in a practice account fills.

## Afterwards, every time

Within two days, write one page: what happened with times, who was affected, why it happened,
what stopped it, and what will be changed so that it cannot happen the same way. No blame.
Keep it with the date in the owner's records, and turn each change into a tested fix.

## Drills

Once before the beta opens and every quarter after that, pick one section and do it for real on
practice accounts or a scratch machine. Write down how long it took and correct the section.
