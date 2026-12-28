# 0071. Contracts that end, and their price jumps

Status: Accepted, 28 December 2026

## Context

Simulated futures and options are being added. Two things in the risk service had no answer
for them. A position in a contract must leave the books when the contract ends, at the same
price the ledger uses. And the pause for a price that jumps (ADR 0052) compares an
instrument with its own usual day, which says nothing for a contract: an option moves many
times more than its underlying, more so near its end, and a new contract has no history.
ADR 0052 left that open and said no such order may be approved on the strength of the check.

## Decision

- **The end is a fact the data service states, and risk asks for it.** Risk keeps a
  contract's end with its position and with each reservation. Each round of the monitor
  finds positions whose end has passed and asks `listFinalSettlements` for them. Where there
  is a final price, the position is closed at it under the account's lock, what it realised
  is booked, and one row is written to `contract_settlements`. All of
  a position is closed at that one price: a fill that risk hears of after the close-out opens
  the position again, and the next round closes that part at the same price, as a row of its
  own. A position that cannot be closed never holds back the others.
- **No event.** A final settlement price has no tenant, is the same on every call and is
  never corrected, so the data service does not publish it and risk does not listen for it.
  Asking cannot lose a message or take one twice. Risk does not read the ledger's postings:
  both close from the data service's fact, and neither trusts the other.
- **It fails to the safe side.** No final price, no answer, a price dated ahead of now, a
  price in another currency (conversion is not built) or one not marked simulated: the
  position stays, valued at the last price risk saw. One contract the data service does not
  know holds back no other. A price of zero is a real final price.
- **A contract's price jump is judged on its underlying.** For a future or option,
  `max_volatility_ratio` reads the days and the price of `underlying_instrument_id`. If
  there is none, or it cannot be judged for want of days or of a usable price, an order that
  adds exposure is refused with `STALE_DATA`. An order that reduces passes. The monitor
  judges resting orders the same way and cancels nothing it cannot judge.

## Consequences

- `positions.expiry`, `reservations.expiry` and `reservations.underlying_instrument_id`
  (migration 0012). A position opened before this change has no end on record, nor does one
  opened while the data service did not answer. The monitor asks for the instrument of every
  such position each round and fills in its venue, its kind of market and its end.
- What a closing at settlement realises is booked to the position, not to a mandate: the
  position does not know which mandate bought it. The mandate's own loss budget therefore
  does not see a contract held to its end. To be settled with the margin work, before a bot
  may hold contracts.
- A decision on a contract asks the data service for the underlying's days and quote, one
  more round trip, only for contracts.
- Futures and options still cannot be ordered: the eligibility table refuses them until
  margin and the options checks are built and reviewed.
