# 0039. When two price sources disagree, neither is believed

Status: Accepted, 24 December 2026

## Context

Version 3.0 asks that a split between feeds is caught and that the affected instrument
cannot be traded on (section 7.1, acceptance scenario AT-17.05). A single feed can be
checked against its own past (outliers, gaps, order), but not against the market.

## Decision

1. The data service can be given a second, independent source per data source
   (`check_feeds`). It is read only to be compared. Its prices are never served.
2. Each time the first source is read, the second is read too, and the two prices are
   compared when both are current. A difference of more than 1% of the lower price flags
   the instrument at once. One comparison is enough to flag.
3. A flagged instrument's quote is served and published with `disputed: true` and
   `stale: true`. `stale` is the flag every consumer already obeys, so the risk check
   refuses new orders (`STALE_DATA`), order estimates and rebalancing stop, and price
   alerts do not fire, with no change in those services. Risk may add a check of its own
   that reads `disputed` and names the cause; the stale flag stays as the floor.
4. Our own price is still shown, marked. The service does not pick a winner, average the
   two, or switch source.
5. The flag clears after three agreeing comparisons in a row, each on a new quote from the
   second source. A second source that is silent, late or broken clears nothing, and does
   not flag anything either.
6. `market.quality/v1` carries `FEED_DISAGREEMENT` once per episode, with both prices, and
   `FEEDS_AGREE_AGAIN` when it ends.
7. `listConnectors` says for each connector whether it is `cross_checked`.

## Consequences

- In the beta no connector has a second source: the simulated market has one source by
  construction, and there is no lawful free second source for exchange prices yet. So
  `cross_checked` is false everywhere on the server, and this protection is proven by tests
  (which pass a second source in) and not yet active. Switching on real prices for trading
  should wait for a second source.
- A second source that is itself wrong stops trading on that instrument. That is the
  intended side to fail on.
- A dispute is held in memory. After a restart the next comparison raises it again.
