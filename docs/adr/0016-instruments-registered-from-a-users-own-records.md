# 0016. Instruments registered from a user's own records

Status: Accepted, 23 December 2026

## Context

The instrument master seeds 23 large caps and one ETF on each of NSE and BSE. A real
Zerodha tradebook holds many more securities, and every unrecognised row waits for review.
The obvious fix, loading the full NSE and BSE security lists, has two problems. The lists
are published on the exchanges' websites under terms of use that restrict copying and
reuse, and no licence or written permission is on file. They also change daily, so a copy
in the repository would be wrong within a week.

The user's own tradebook already states, for each trade, the exchange, the trading symbol
and the ISIN. That is the user's record of their own trades, and they upload it to us to
have it kept.

## Decision

- **A security is recognised by its ISIN, taken from the user's own file.** When an import
  row names a venue and a valid ISIN that the master does not hold, the ingress service
  asks the data service to register it (`registerInstruments`). No exchange list is copied.
- **Registered instruments belong to one tenant.** They are stored with `tenant_id` under
  forced row-level security, and another tenant cannot find, read or price them. One
  tenant's holdings therefore never show in another's search, and one tenant cannot plant
  a misleading symbol in front of anyone else.
- **They are marked `provisional: true`** with `data_source: USER_HISTORY`. Like every NSE
  and BSE record (0015), they have **no price**. They exist so that imported history has a
  stable instrument ID. They cannot be traded, backtested or charted.
- **Only what can be checked is accepted.** Venue must be NSE or BSE. The ISIN must be an
  Indian ISIN with a correct check digit. The symbol must be a plain trading symbol. The
  identity of a registered instrument is (tenant, venue, ISIN): the symbol first seen is
  kept as its label, and a later file that uses another symbol for the same ISIN maps to
  the same instrument. A tenant may register at most 20,000.
- **The seeded master wins.** If the master holds the venue and ISIN, that record is
  returned and nothing is registered.
- **Rows without an ISIN** map only by exact symbol against the seeded master, never
  against provisional records, because a symbol alone can be reused by another company.

## Consequences

- Any NSE or BSE cash-market trade in a tradebook that carries its ISIN is imported
  without review. Rows with no ISIN and an unseeded symbol still wait for review.
- A provisional instrument has a generic tick size (0.01), lot size (1) and name (its
  symbol). These are labels only: nothing trades on them.
- Futures and options carry no ISIN in a tradebook and are not covered here.
- When a licensed reference-data source is on file, a later record can replace provisional
  records with licensed ones. The instrument IDs must be kept, since trades point at them.
- The ISIN check digit proves the code is well formed, not that the security exists. A
  user can register a made-up but well-formed ISIN, and it affects only their own tenant.
