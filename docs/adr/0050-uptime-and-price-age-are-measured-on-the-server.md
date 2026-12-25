# 0050. Uptime and the age of prices are measured on the server, strictly

Status: Accepted, 25 December 2026

## Context

Version 3.0 (section 17) proposes targets for a month: the control API is available 99.9% of the
time (V3-17.03), trading and risk 99.95%, "fail-closed outages still counted" (V3-17.04), and 95 of
100 live prices are on the screen within a second of the event at the exchange (V3-17.08). The
monitoring said when something was down now. Nothing added it up, and nothing knew the screen.

## Decision

**A month is the last 30 days**, worked out by Prometheus (`platform/monitoring/targets.yml`) and
printed by `platform/server/targets.sh`.

**Uptime is time and requests together**: the share of the time it could be used, times the share of
what was asked that got an answer. On a small beta most outages meet no request, and some faults
fail requests while every service calls itself ready. Either alone would look too good.

- *The control API* is the whole API and the web app that people use. Time: both public addresses
  answer, tried every 15 seconds. Requests: each service counts the authorized ones that ended in
  an error of ours (status 500 and above). A refusal for a missing sign-in, a missing right or too
  many requests is not an authorized request. The public keys,
  which the monitoring itself asks for all the time, are not counted either.
- *Trading and risk* is the chain an order needs: control, data, ledger, order manager, Passport
  and risk are all ready at the same time. Requests: orders refused because a service did not
  answer, whether it was risk itself, the Passport, or what risk asked (the instrument, the
  account). That refusal is the safe outcome, and it counts as a failure.
- Nothing is taken out as planned. Deployments count, and so does time in which the monitoring did
  not run, because a server that is off does not measure either.

**The age of a price is measured by the screen that shows it, without comparing two clocks.** The
answer to `getQuotes` says when it was made (`served_at`). A screen adds up `served_at - as_of`,
both from the server's side, and the time from sending its request until the price was drawn, from
its own clock. That includes the way of the request, so it is slightly too long and never too
short. The screen sends the number, `screen_lag_ms`, with its next request for prices. It counts
only for prices of a real market that is open and not stale.

**This is not product analytics** (ADR 0038): one number in milliseconds, added to a total per price
source. Who sent it, for what, and when are not kept, so it needs no consent.

## Consequences

- The probes run on the server itself. They go out through the public address, but a fault of the
  internet between the server and a person is not seen. A second location could see it later.
- A stop shorter than 15 seconds can be missed.
- If the data of Prometheus is lost, the measuring begins again and what was down before is
  forgotten. `targets.sh` says over how many days it measured; fewer than 30 is not yet a month.
- Not counted as requests: errors that the edge gives by itself when a service is gone (its time is
  counted), and what a service answered between the last reading, up to a minute, and its stop.
- An order whose outcome stays `UNKNOWN` is not counted as unanswered. The order manager asks the venue
  about it again on every pass.
- The first full month is 30 days after the release that brings these rules. Until then the numbers
  are over the time measured, and none of the three requirements can be closed.
- A screen can send a wrong number. Only a person who may see real prices can, and it changes
  nothing but this total.
- The screens ask for prices every 5 seconds, and the CoinDCX connector reads the exchange at most
  every 2 seconds. The number tells how old a price is when it appears, not how long it then stays.
  Showing every change within a second needs prices to be pushed, which is a separate decision.
- Prometheus and the probe now read their files again by themselves. Before, a new release brought
  new alerts that the running Prometheus did not load.
