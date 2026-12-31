# 0094. A price gap bot trades between two simulated exchanges

Status: Accepted, 31 December 2026. Adds a strategy kind to 0032 and the records after it. The
rules that keep the platform in simulation do not change.

## Context

The owner asked for what is told of bots on the Solana chain: watch several exchanges, buy a thing
where it is cheaper and sell it where it is dearer, by itself, for coins, shares, futures and
options. The story comes with a profit that nobody has shown. This platform does not repeat it.

What our data allows, checked on 31 December 2026:

- **Coins.** One exchange, CoinDCX, gives us real prices, and only for our own testers (0015,
  0044). A gap needs two. Its ticker does not say how much is on offer.
- **Shares.** NSE and BSE are reference records without prices. Simulated orders at real share
  prices are refused until a lawyer has confirmed the rule (0033).
- **Futures and options.** Ours are simulated, and their prices are worked out from the price of
  what they are on (0076, 0078). They never drift apart from it, so there is no gap to trade.
- **Exchanges on a chain.** V3-02.11 keeps these to research until their law is settled. The terms
  of the interfaces we read allow our own look at them, not passing the prices on.

## Decision

- **A second simulated exchange, SIM2,** lists some of what SIM lists. Its prices follow those of
  SIM. Now and then a gap opens and closes within minutes. How often and how wide is our choice
  and was not measured anywhere.
- **Every screen says so.** A gain on these gaps shows that the mechanism works. It says nothing
  about a real market, where most gaps are smaller than the costs and faster traders close the
  others within milliseconds.
- **The same thing is recognised by fixed rules:** a coin by its base currency, a real share by its
  ISIN, a simulated share by its symbol, always with the same currency and contract size. A
  generated price is never compared with a real one.
- **Every way round is compared at every look,** between all listings the bot was given, and ranked
  by what is left. Taking the best of many finds the wrong prices too, so the bot asks for 0.05
  percentage points more with each doubling of the ways round. That number is a cautious choice.
- **Costs are those of the real market:** the charges of an Indian broker or coin exchange, tax
  deducted at source included, for both orders, with an allowance for a moving price. The simulated
  venue charges less, and the bot shows its result with the real charges.
- **Every doubt means no trade:** an old or disputed quote, two quotes more than five seconds apart,
  an unknown size, or a gap above ten percent, which is taken for wrong data. A gap has to be there
  at two looks in a row.
- **It buys holdings first.** Nothing is borrowed, sold short or moved between exchanges, so it can
  only sell what it already has on the dearer one. Those holdings rise and fall with the price, and
  a stop on the worth of everything together sells them. When one exchange has no usable price, the
  lowest usable bid for the same thing elsewhere says what a holding is worth. When no exchange has
  one, the stop cannot be checked: the bot says so and buys nothing until it can.
- **Two orders, one after the other.** Both are limit orders that trade at once or not at all,
  and give way by no more than the allowance that was counted as a cost. The sale goes out only for what the purchase filled. What it leaves over is sold at the next look at
  the best bid, and the bot then leaves that thing alone, twice as long each time it happens. A left-over nobody
  buys is offered again after a growing pause, at most ten minutes.
- **It learns in one direction.** What recent trades fell short of what was expected is added to
  what it asks for, for a day. Good trades never lower the bar.
- **Nothing goes around the other rules.** Each order has its own permission check, risk decision
  and signed record. A look without an order is not a signed record. It is counted, and the last
  look is shown with the reason for each way round.
- **No test on past prices is offered.** A candle does not show what two exchanges asked and offered
  at the same moment, so a test on candles would invent its result.

## Consequences

- A look every 15 seconds is far too slow for a real exchange. This bot is for learning and for
  judging the idea, not a sketch of something that could be switched to real money.
- With several pairs the bot needs holdings in all of them, so each gets a smaller part.
- Gaps of futures and options need a simulated contract price that can drift, and gaps of real
  coins and of exchanges on a chain need a second source we may use. Both are left for later, the
  second only to watch.
