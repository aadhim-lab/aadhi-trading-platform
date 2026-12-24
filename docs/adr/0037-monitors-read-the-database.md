# 0037. Monitors count in the database, not in the services

Status: Accepted, 24 December 2026

## Context

Version 3.0 (section 17) asks for monitors beyond "is it up": the Passport signer, intake lag,
replay isolation, cost calibration and policy expiry. Each could be a number that a service reports
about itself. A service that is wrong would then also report on itself wrongly.

## Decision

- `platform/monitoring/write-monitors.sh` runs `monitors.sql` every minute in a read-only
  transaction, and writes the results where the monitoring already reads the backup times.
- The checks compare what different services recorded: an approval in risk's table against the
  signature in the Passport's, an approval against the permission it rests on.
- Only counts, ages and ratios leave the database. No line names a workspace or an account.
- A service's database role must reach nothing but its own schema. This is checked for every
  service, and it is how replay is kept away from orders.
- If the counts cannot be made, the last ones stay and an alert says that they are old.

## Consequences

- The script reads tables of several services. The schemas are not a public interface, so a
  migration that renames one of these columns must change `monitors.sql` too. A test runs it on
  the migrated schemas of all services and fails otherwise.
- A calibration alert says that costs differ from the model. It never changes a rate.
