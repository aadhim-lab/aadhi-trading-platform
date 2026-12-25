# 0053. A guided start uses a real exchange's prices where the person may have them

Status: Accepted

## Context

The rules of record 0047 named one crypto instrument, on generated prices. The owner has a real
exchange's prices for their own use (record 0044), yet their guided start, and the bots it leaves
running (record 0051), still tested and traded on generated ones. Generated prices hold no
pattern, so nothing learned there says anything about a market.

## Decision

- **Real prices first, for those who may use them.** Rules version `guided-start@2` names for
  each market a list of places in order. Crypto is BTC/INR at CoinDCX, then BTC/INR of the
  simulated market. The first one that the person may see, and whose daily prices a connector
  serves, is used. Nobody gains access by this: the data service decides with the person's own
  token, and everybody else gets generated prices as before.
- **Real and generated prices are never held against each other.** When a market has real prices,
  markets with generated ones are left out of the plan, unless the person asks for one by name.
- **An exchange that fails is not replaced.** If its prices do not come, the candidates read as
  not tested, a daily check counts as not completed, and a bot takes on nothing new. No plan
  changes over to generated prices in the middle.
- **Only the prices are real.** Money and orders stay simulated: the simulated venue is the only
  one that takes orders. The plan says so in its first note.
- **The provider's line stays with the results.** A plan, a backtest with its curve and its trades,
  a comparison of versions and a final check worked out from such prices carry `sharing_notice`,
  and the web shows it. A backtest stored before this record names no provider in it. The phone
  still has to show it for a guided start and a strategy test.
- **Attempts are counted apart.** Rules tried on real prices are a strategy of their own, so tests
  on generated prices do not count as earlier attempts at them.

## Consequences

- A plan made before this keeps the prices it was tested on. Real prices need a new guided start.
- The test reads three years of daily candles. If the exchange has fewer for this market, the test
  uses what there is or says that it is too little.
- The pause while a price jumps (record 0052) works on the exchange's own daily candles. A day of a
  market that never closes runs from midnight to midnight UTC.
- An older backtest that mixed real and generated instruments was stored as generated, so it still
  shows no line. Only the one person of that workspace can read it.
- BTC/INR is one market of one exchange, which can be thin. The cost model is an assumption for it.
