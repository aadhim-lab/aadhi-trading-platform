# 0038. Product analytics by consent, on our own server

Status: Accepted, 24 December 2026

## Context

Version 3.0 (section 6.1) asks for consented product analytics with funnel and cohort numbers, and
no trading secrets in them. The usual tools send every click with free properties to another company.

## Decision

- It is off until a person says yes in their own settings, and a no deletes what was counted. When
  the notice changes, everybody counts as not asked. The answers are kept as the proof of consent.
- A client can only send names from a closed list of screens. There is no field for text, an ID, an
  instrument or an amount, and unknown fields are refused, so trading data cannot slip in.
- The server checks the consent again with every request, and uses its own day.
- Counts are kept per person and day for at most 180 days, in the control service's database, under
  row-level security. Nothing goes to an outside service.
- A workspace cannot see them, because its administrators could watch their staff with them. The
  person asked agreed to help the product, not their employer.
- The platform's operator reads a report with `platform/server/product-report.sh`: how many people
  open each screen, and how many come back week after week. A group of fewer than 5 people is shown
  as "fewer than 5".

## Consequences

- The numbers describe the people who agreed, not everybody.
- A new screen needs a new name in the contract.
- Experiments, plans with prices, and a form for feedback are not built. They are for the paid pilot.
