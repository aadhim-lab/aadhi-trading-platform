# 0062. Only signed rules are tested

Status: Accepted

## Context

Version 3.0 section 8.1, step 3, asks that the sandbox runs a signed version. A version had a
hash, kept next to the rules in the same database. That finds an accident. Whoever can change the
rules there can change the hash with them, and a result, an approval and a bot would then stand
for rules nobody looked at.

## Decision

- **The Passport service signs a version before it is saved** (`signStrategyVersion`). What is
  signed: the version, its strategy, the hash of its rules, the SDK version, its author and the
  time. If it cannot be signed it is not saved.
- **The record lies where the research service cannot write.** It is one event in a chain of its
  own, in the Passport service's append-only store, next to the records of model changes. It is
  no trading decision and cannot be read as one.
- **One version, one record, for ever.** Asked again with the same content the Passport service
  gives the record it has. Asked with other content it says no.
- **The research service asks before every run**: a backtest, a repeated test of an autopilot, a
  locked evaluation. If the answer is no, the test fails and says that these are not the signed
  rules. If there is no answer, nothing is tested.

## Consequences

- Saving and testing a strategy needs the Passport service.
- A version saved before this release has no record. It is signed the first time it is tested, as
  it is then. What happened to it earlier cannot be shown.
- A bot reads its rules from the research service, which checks their hash but does not ask for
  the record. Whether a bot should also stop when the record does not match is a question of order
  safety and is left to that work.
- Development and tests of the research service alone may run without a Passport service and then
  sign nothing. A deployed service may not.
