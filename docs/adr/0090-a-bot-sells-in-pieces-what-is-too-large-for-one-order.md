# 0090. A bot sells in pieces what is too large for one order

Status: Accepted, 29 December 2026

## Context

An account's limits name the largest single order. Risk holds every order to it, also one that
only sells. What a bot holds can be worth more than that: it was bought in several orders, as
with regular buying, or its price rose since. The bot asked to sell all of it in one order, and
risk refused it on every candle. Two things followed.

- A stop for the whole holding never rested in the market.
- At a take profit or an exit rule the resting stop had been cancelled first. The sale was then
  refused, so the holding had neither, and after five refusals the bot halted.

## Decision

- **A bot's sale that is larger than the largest order is sent in several.** Risk's own preview
  says what the limit is and what the order counts for, so the size is never worked out from
  another price. Each piece is an order of its own with its own Passport record, and risk
  decides it like any other. The limit itself is unchanged and holds for every piece.
- **The pieces go in the same pass**, one after the other, at most 20. What a sale of
  everything still leaves is asked for again on the next candle, as before. Where 20 resting
  pieces do not cover the holding, the pass says how many units have no order. The 20 stay,
  and the rest gets an order of its own on the first candle on which the limits let it.
- **One sale is one sale.** When risk refuses a piece, what is left of the sale is dropped and
  it counts as one refusal. Research is told of it once, with all its units.
- **It is measured at the price it goes at.** Where the price of a limit sale had to be raised
  to what risk takes, the preview is asked again at that price.
- **The pieces of a resting order are one order to the rules.** They carry the tag the rules
  gave with a number after it. They stay while together they are what the rules want, are
  replaced together when the price or the size changes, and are cancelled together. A strategy
  sees one resting order and gets its fills under the tag it gave.
- **None is too small.** Where the rest would be below the instrument's smallest order, the
  piece before leaves more of it over. Where that cannot be done, the order goes whole and risk
  says why it refuses it.
- **Each piece is sent once.** What is left is stored with the plan before the piece goes, under
  its own client order ID, so a pass that is cut off goes on where it stopped.
- **Purchases are not split.** The limit is there to hold those back. A purchase above it is
  refused as before.
- A person who sells by hand still gets the refusal and its reason, and chooses the sizes.

## Consequences

- Market sales in pieces are filled one after the other, so later pieces can get another price.
  A backtest sells in one fill and does not show this.
- Every sale of a bot now asks risk's preview first, not only one with a limit price. When risk
  does not answer, nothing is sent and the pass is tried again, as it already was.
- Proved by `services/oms/tests/test_bot_large_sales.py` (V3-02.12, V3-13.07), one of them a
  property test on the sizes.
