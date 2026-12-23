# 0029. One eligibility table, refused by default and marked unconfirmed

Status: Accepted, 23 December 2026

## Context

Version 3.0 (sections 2 and 6) asks for a server-enforced table of what may be traded, by
market, mode and region. Most of the answers are legal ones. No lawyer has reviewed any of
them, and Claude cannot stand in for one.

Simulated trading is not free of the question either:

- On 4 November 2024 the Indian regulator SEBI warned the public against platforms that offer
  virtual or paper trading based on the prices of listed companies
  ([summary by Khaitan & Co](https://www.khaitanco.com/thought-leadership/SEBI-Cracks-Down-on-Unauthorised-Gaming-and-Trading-Platforms)).
- From 1 July 2026 exchanges and intermediaries may share prices for investor education only 30
  days late
  ([SEBI circular of 8 May 2026, forwarded by NSE](https://nsearchives.nseindia.com/content/circulars/COMP74156.pdf)).

## Decision

- One table in `aadhi_sdk.eligibility`, by kind of market, order mode and whether the prices are
  real or generated. What is not allowed there is refused. The risk engine checks every order
  against it (`market_eligible`), and `GET /v1/eligibility` publishes the same table.
- Real money is refused in every row, on top of the lock in `aadhi_sdk.safety`.
- Simulated orders are allowed for shares, funds traded on an exchange and crypto spot at
  generated prices, and for crypto spot at real prices, which only our own testers can see.
- Simulated orders in shares and exchange-traded funds at **real** prices are refused until a
  lawyer confirms them. No such price feed exists today; this stops one from opening the door.
- Kinds of market the simulator does not model (margin, expiry, funding) are refused, because
  the results would be wrong.
- Every row says `legal_review: UNCONFIRMED` and lists what must be confirmed. Clients show this
  as open questions.

## Consequences

- Confirming a row is a reviewed code change that names who confirmed it and until when.
- Country is not part of the table yet. No answer depends on it while real money is refused
  everywhere, and the workspace's country is not recorded. Both come before any live mode.
- Backtests are not orders and are not covered.
- Tightening a row also stops people from closing a simulated position in it. Handle that
  before a row that has positions is closed.
