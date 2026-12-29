# Alerts: what each one means and what to do

Alerts are defined in `platform/monitoring/alerts.yml`. Look at the server first:
`sudo /opt/aadhi/repo/platform/server/status.sh`. Prometheus is reachable through an SSH
tunnel only: `ssh -L 9090:127.0.0.1:9090 aadhi@<server>`.

Whatever fails, the safe state holds by design: risk fails closed, so while risk or control
cannot answer, no order intent is released. During the beta all orders are simulated.

## ServiceNotReady

A service has not answered ready for two minutes. `docker compose logs --tail 200 <service>`.
Common causes: the database is down (see DatabaseDown), a missing secret file after adding a
service (run `init-secrets.sh`, then deploy), a failed migration. If it started right after
a deployment, roll back.

## WebDown

The web app does not answer inside the server. `docker compose logs --tail 200 web`, then
`docker compose restart web`. The mobile apps and the API are not affected.

## PublicAddressDown

The site is not reachable from outside over HTTPS although the server is up. Check that the
DNS records still point at this server, that ports 80 and 443 are open (`ufw status`), and
`docker compose logs --tail 200 edge` for certificate errors.

## CertificateExpiresSoon

Renewal normally happens a month ahead by itself. If this fires, renewal is failing: look
for `acme` errors in the edge log. The usual causes are a changed DNS record or port 80
being blocked.

## MonitoringTargetDown

Monitoring cannot reach one of its own sources. Restart that container. While it is down,
the alerts that depend on it are blind.

## UptimeTargetMissed

Version 3.0 allows 43 minutes in 30 days in which the web app or the API does not answer, and 22
minutes in which an order could not be decided. More than that is gone, and it is still growing.
`sudo /opt/aadhi/repo/platform/server/targets.sh` prints the numbers. The alerts ServiceNotReady,
PublicAddressDown and ManyServerErrors say what is failing now; fix that first. Every deployment
costs some seconds, so hold back releases that can wait. A gap in the monitoring itself counts as
time down, because a server that is off does not measure either.

## OrdersNotAnswered

An order was refused because its record could not be started or signed, or because risk did not
answer. That was the safe outcome. `docker compose logs --since 1h oms risk passport | grep -i
warning` names the service. If it happened during a deployment, nothing has to be done.

## PricesStale

Most prices given out from one source are older than its limit, although its market is open. For
`EXCHANGE_PUBLIC_INTERNAL` that is CoinDCX: look for `feed did not answer` in
`docker compose logs --since 1h data`. The service waits longer after each failure and tries again
by itself. Orders on stale prices are refused, and the generated markets are not affected.

## ManyServerErrors

More than 5% of requests fail with a server error. Find the service in the edge log
(`docker compose logs edge | grep '"status":5'`), then read that service's log.

## ManyRefusedRequests

The rate limit refuses more than five requests a second. Either someone is guessing
passwords (the edge log shows one address on `/v1/auth` or `/session`) or a client is in a
loop. Accounts are also protected individually: five wrong attempts lock an account for a
growing time. Block a persistent address with
`sudo iptables -I DOCKER-USER -s <address> -j DROP` (until the next restart) or in your
provider's firewall. `ufw` alone does not block it, because Docker publishes the site's ports
past `ufw`.

## DiskAlmostFull

Less than 15% of the disk is free. `docker system df`, `du -sh /var/backups/aadhi`. Remove
unused images with `docker image prune -a` (never volumes). If the database is what grows,
plan a larger disk; do not delete backups to make room unless the second location has them.

## MemoryAlmostFull

Less than 10% of memory is available. `docker stats --no-stream` shows which container.
Every container has a limit, so one of them misbehaving is restarted by Docker; a steady
shortage means the server is too small.

## ClockNotSynchronised

Sign-in codes, tokens and the time on every recorded decision depend on the clock.
`chronyc tracking`, then `systemctl restart chrony`.

## DatabaseDown

PostgreSQL does not answer. `docker compose logs --tail 200 postgres`. A full disk is the
usual cause. Every service reports not ready until it is back; nothing is lost that was
committed. If the data files are damaged, restore: [backups.md](backups.md).

## DatabaseConnectionsHigh

More than 80% of connections are in use. `docker stats` and the service logs show which
service holds them; restarting that service frees them. If it repeats, it is a defect to
fix, not a limit to raise.

## BackupTooOld

No backup has succeeded for 26 hours. `systemctl status aadhi-backup.service` and
`journalctl -u aadhi-backup.service -n 100`. Run `backup.sh` by hand to see the error. Do
not deploy until a backup succeeds.

## BackupNotOffsite

Backups succeed but do not reach the second location. Check `AADHI_BACKUP_REMOTE` in
`/etc/aadhi/server.env` and the credentials in `/etc/aadhi/rclone.conf`. When the copies go to
another server at night, see `journalctl -u aadhi-offsite.service -n 50`: it says whether that
server had no memory to spare. Until this is fixed, losing the server loses the data.

## ChangeLogNotShipped

The database's change log has not left the database for more than five minutes. The hourly
backup still runs, so losing the server now would cost up to an hour of data instead of
minutes. `journalctl -u aadhi-log.service -n 50`, then run `ship-log.sh` by hand. The usual
causes are a full disk and a second location that does not answer. If the message says that
pieces are waiting inside the database, look at its log: it cannot write to
`/var/lib/aadhi/wal`. Fix this the same day, because the waiting pieces fill the disk.

## RecoveryTestTooOld

Recovery to the last minute has not been proven for eight days.
`journalctl -u aadhi-restore-test.service -n 100` and run `recover-to-latest.sh --test` by hand.
A new full copy (`ship-log.sh --base`) helps when a piece of the log is missing.

## RestoreTestTooOld

No backup has been proven restorable for eight days. `journalctl -u aadhi-restore-test.service -n 100`
and run `restore-test.sh` by hand. A backup that does not restore is not a backup: treat
this as urgent even though nothing is visibly broken.

## ApprovalWithoutSignature

An order was approved in the last day and its signed record cannot be found. Risk has the record
signed before it approves, so either rows were removed or a defect let an order through. Halt
trading for every workspace, keep the database as it is, and follow "Data leak or stolen access"
in [incidents.md](incidents.md) until you know which.

## EventsNotTaken

A service has published something that a subscriber has not taken for more than two minutes. The
event is safe in the database and is sent again until it is taken. The log of the service named in
the alert says which address refuses (`event not published`); then read that service's log. Until it
is fixed, portfolios, costs and alerts are behind. Do not remove the waiting row.

## RoleReachesTooFar

A service's database role can use another service's data, or a table holds workspace data without
row-level security. For replay it matters most: replay must never reach orders. Nothing in the
releases grants this, so somebody changed it by hand or a migration is wrong. Find the grant with
`\dn+` and `\du`, revoke it, and check in the audit trail who was at work.

## CostModelOff

Over the last 30 days and at least 50 trades, real costs were more than 1.5 times, or less than two
thirds of, what the cost model expects. Opportunities are then judged with the wrong costs. Compare
the fee schedule with the venue's current one first. Then have a researcher propose a new cost
calibration; a risk officer approves it.

## ApprovalOnEndedPermission

An order was approved although the permission (mandate) it rests on had expired or been revoked. An
order that only reduces a position may still go after the end date, and is not counted
([ADR 0055](../adr/0055-an-ended-permission-still-lets-a-bot-sell.md)); after a withdrawal none may. The
alert relies on what risk recorded, so it cannot show a mistake in that rule itself; the tests of
`only_reduces` guard it. The
risk engine checks this for every order, so this is a defect. Halt the affected workspace and keep
the risk log.

## BotPermissionEnding

Running bots rest on a permission that has ended or ends within three days. Nothing unsafe happens:
after its end date a bot buys nothing more and still sells what it holds by its own rules. Tell the
workspace, so that its owner makes a new bot with a new permission, or sells and stops the bot.

## AutopilotTestMissed

An autopilot repeats the tests of its strategies once a day, and one was due more than an hour ago
without being made. The checker inside research looks every five minutes. `docker compose logs
--since 2h research | grep 'daily check'` shows an attempt that broke off. If there is none, restart
research: the checker starts with it and makes the missed test. Nothing unsafe happens meanwhile:
three days after the last completed test the autopilot's bots stop buying, and still sell by their own rules.

## AutopilotTestFailed

The last attempt to repeat the tests could not be completed, so the choice stands as it was and is not
made to last longer. The usual cause is missing prices: look at PricesStale and at the log of data.
The autopilot's own page gives the reason for each strategy. It is tried again every six hours, and the
alert ends with the first test that completes. That no strategy passes is a result and raises nothing.

`status.sh` prints the numbers behind both alerts: when the oldest last test was completed
(`aadhi_autopilot_last_test_timestamp_seconds`, in seconds since 1970) and for how many autopilots a
strategy passed, runs as practice, or none may trade (`aadhi_autopilot_choices`).

## PermitEnding

A connector or a legal rule has reached its end date or does so within 14 days. On that date new
orders that add exposure and depend on it are refused for everyone. `operator.sh permits list` names
it. Renew it with evidence, or suspend it on purpose, which also ends this alert:
[connectors-and-legal-rules.md](connectors-and-legal-rules.md).

## ReleaseNotRunning

`platform/release` on `main` names one commit and the server runs another for over an hour.
`journalctl -u aadhi-release.service -n 100` says why. Usual causes: the images of that commit
were not built (Actions, Images), the release did not start and the server went back to the one
before, or somebody rolled back by hand. Put the commit that should run into `platform/release`,
through a pull request.

## CustomerEmailNotLeaving

The mailbox for customers' alerts does not take mail. The alerts themselves are in the app as
always. The reason is in the control service's log (`an email was not sent`): `SMTPAuthenticationError`
means the password changed, `OSError` that the relay or the provider cannot be reached, and
`SMTPSenderRefused` or `SMTPDataError` usually that the provider's sending limit is used up. Set the mailbox again with
`platform/server/customer-mailbox.sh`, or switch email off with its `--off`.

## MonitorsNotRunning

The counts from the database are old. `journalctl -u aadhi-monitors.service -n 50`, then run
`sudo platform/monitoring/write-monitors.sh` to see the error. The usual cause is the database.
