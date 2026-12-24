# 0043. The load of the closed beta, and how it is measured

Status: Accepted, 24 December 2026

## Context

Scenario AT-10.01 asks for a load test on the beta server against "the stated capacity and
latency targets". Version 3.0 states the latencies (V3-17.05 to V3-17.09). The only capacity it
states, 10,000 users and 100 order intents a second (V3-17.02), belongs to the enterprise phase
and needs more than one machine. The capacity of the closed beta was not written down anywhere.

Records of decisions and the audit trail refuse deletion, so a test workspace on the real
database would stay there for good.

## Decision

**The closed beta must carry**, on its one server, for eight minutes without a break:

- 100 people signed in, 25 of them with the trading screen open. A screen reads what the web app
  reads, as often, and holds its live connection. Together that is about 20 reads a second.
- 2 simulated orders a second, and a stop of an account with a waiting order about once a second.

**It passes when**, at the same time:

| What | Target |
|---|---|
| Every kind of read, 95 of 100, through the edge | 300 ms |
| Risk decision, 95 of 100 | 50 ms |
| Order accepted until handed to the venue, 95 of 100 | 150 ms |
| Stop until the waiting order is cancelled, 99 of 100 | 1 s |
| Failed requests | at most 0.1% |
| Orders lost or doubled, records incomplete, trades not booked, live connections dropped | none |

The times inside the platform are read from the signed record of each order, not from the
program's own clock. The one for risk also holds the way there and back, so it is a little
longer than the decision itself.

**It never runs beside real data.** On the server the platform is stopped for the test and the same
release is started on empty volumes, with its own change log so that nothing of it reaches the
backups. Afterwards the volumes are deleted and the platform is started again on its own data.
The program stops itself when more than 1% of the requests fail, when less than 10% of the
memory is available, or when its time is over. It is sent to our own server only.

**The result is evidence only from the beta server.** The run in the pipeline is a rehearsal: it
shows that the procedure works. The report of the run on the server is kept in
`tests/acceptance/AT-10/` with the commit it measured, and a test compares it with this table.
Until then AT-10.01 is open.

## Consequences

- The program runs on the machine it measures and takes part of its four processors. The numbers
  are therefore worse than a user would see from the server, and leave out the internet between.
- The platform is not reachable for up to about 20 minutes during the test. It is announced.
- Passing says nothing about more people than this. V3-17.02 stays open until its phase.
- Prices are synthetic and the venue is simulated, so nothing here measures a real feed or broker.
