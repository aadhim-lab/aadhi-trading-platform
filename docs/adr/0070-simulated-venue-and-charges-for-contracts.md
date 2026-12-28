# 0070. The simulated venue knows a contract's end, and contracts have their own charges

Status: Accepted, 28 December 2026

## Context

Records 0046 and 0048 list simulated futures and options, price them and book them. This is
the third part: what the simulated venue (`adapters/paper`) does with an order in one, and
what such an order is charged. Nothing is tradable yet. The eligibility table (record 0033)
is unchanged until the risk part is in and reviewed.

The venue filled from quotes alone and knew nothing about an instrument. That is enough for
a share. A contract ends, is worth quantity x price x multiplier, and is charged differently.

## Decision

1. **The venue is given the instrument's terms** by a `TermsSource`, as it is given quotes:
   asset class, contract multiplier and expiry. Without a terms source it behaves exactly as
   before. With one, an instrument whose terms cannot be read is not traded: the order is
   rejected, and an order taken back after a restart waits until they can be read.
2. **A contract's end is final at the venue.** An order in a contract that has ended is
   rejected. An order still open when its contract ends is `EXPIRED` by the next `advance()`,
   which the order manager hears like any other change and so releases what risk had set
   aside. A fill is timed 120 ms after its match, so nothing is matched in the last 120 ms:
   no fill carries a time at or after the end, which the ledger would refuse (record 0048).
3. **Contracts are charged by their own schedule**, `aadhi_sdk.fees.SIM_CONTRACTS`, on
   quantity x price x multiplier (for an option that is its premium): brokerage, exchange
   charge, transaction tax on a sale, stamp duty on a purchase, the regulator's charge, and
   tax on the charges. Brokerage is per order, so an order that fills in parts pays it once.
   Shares and crypto keep `paper-v1`.
4. **The schedule is a placeholder and says so.** The simulated exchange is fictional and
   has no charges of its own. The figures have the shape of what one Indian broker publishes
   for index futures and options, read on 24 December 2026, and are marked `ASSUMED`. A
   version is never changed; new figures are a new version.
5. **A bought contract that ends with a value is charged at its end.** The ledger books the
   schedule's transaction tax on the value a bought future or a bought option is settled at.
   A contract that ends worthless is charged nothing, and neither is a sold one. The schedule
   version is kept with the recorded final price, so booking the same contract again later
   gives the same charge.

## What is not modelled

- Brokerage on a contract that expires or is exercised.
- Cost analysis does not see the charge at the end of a contract, because no fill carries
  it. Its summary of an order in a contract held to its end is short by that charge.
- Margin. The venue does not hold or call margin; it belongs to the risk service, in the part that follows.
- A real exchange rounds some taxes on the day's total. Each fill is rounded on its own
  here, so a day of many fills can differ from a contract note by a rupee or so.
- Depth beyond the quoted size, as for every other instrument at this venue.

## Consequences

- The order manager must give the venue a terms source before contracts are opened. Until
  then the venue does not know a contract from a share, which is one more reason the
  eligibility table stays closed.
- Cost analysis and the preview of an order must use the contract schedule for a contract.
- No text may say that any contract or strategy is or will be profitable.
