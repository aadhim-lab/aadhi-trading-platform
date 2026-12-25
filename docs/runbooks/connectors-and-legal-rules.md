# Connectors and legal rules

What the platform may rely on: each connector (a partner or venue) and each legal rule (a kind
of market, at generated or real prices). Decision record:
[ADR 0049](../adr/0049-connectors-and-legal-rules-that-end.md).

Suspend one when a partner withdraws, a contract is in doubt or a rule may no longer hold.
Do it first and ask later: it costs little and is lifted with one command.

```
cd /opt/aadhi/repo
sudo platform/server/operator.sh permits list
sudo platform/server/operator.sh permits suspend --connector SIM --reason "Contract in doubt" --by "your name"
sudo platform/server/operator.sh permits suspend --legal-rule CRYPTO_SPOT:GENERATED --reason "..." --by "your name"
```

From that moment, for everyone and on every client:

- a new order that adds exposure is refused, and an approval not yet sent is withdrawn;
- resting orders that would add exposure are cancelled within a few seconds;
- cancelling, orders that only reduce a position, and reconciliation go on.

Suspending the connector `PAPER`, the simulated venue, stops new exposure everywhere.

To put one back in force, or give it an end date. On that date it stops by itself:

```
sudo platform/server/operator.sh permits allow --connector SIM --no-end-date \
  --evidence "contract of 3 January, signed" --reason "Contract renewed" --by "your name"
sudo platform/server/operator.sh permits allow --legal-rule EQUITY:GENERATED \
  --until 2027-03-31T23:59:59+05:30 --evidence "opinion of ..." --reason "..." --by "your name"
```

A name that is not on record is refused, so a typing mistake cannot look like a suspension. A
new connector needs `--new`. Allowing one opens nothing that the eligibility table refuses.

The alert `PermitEnding` warns 14 days before an end date.

A bot whose order is refused for this reason stops, and a person starts it again.
