# 0095. Real price gaps are watched, and judged on new days

Status: Accepted, 31 December 2026

## Context

The gaps on the simulated exchanges are made by us (ADR 0094), so they cannot show whether real gaps
pay. The owner wants many combinations tried. The best of many looks good by chance alone, so what a
search finds says little about the next day.

## Decision

- **The data service looks about once a minute** at the best bid and ask of every market on CoinDCX,
  and works out every way to buy a coin and sell it again after costs, in rupees and through USDT.
  A way through USDT goes through three pairs.
- **Costs are counted in full:** the published fee with GST for each order, the 1% tax deducted on
  every sale of a coin, USDT included, and a small allowance for a moving price.
- **Picking and judging are separate.** A way is picked when it leaves more than a bar at two looks in
  a row. The bar rises with the number of ways compared. From the next day on, each time it shows
  enough again counts as one try, at most one an hour, and the try is judged by the look after it.
  There is no verdict before three later days and ten tries. The day it was picked never counts.
  A gap above ten percent is taken for wrong data, so it is neither picked nor counted as a try.
- **The list holds fifty.** A finished one makes room for a new one and is still counted, so that not
  only the good ones stay in view. When none is finished, the screen says that the list is full.
- **No order.** The watch has no path to the order manager. It is not a source for a bot.
- **Shown to one workspace only,** the one with the permission of ADR 0044, with the line that the
  figures are not for sharing. Everyone else is told that nothing is available.
- **The memory is one row without a tenant.** It holds nothing about a person or a workspace.
- It has its own switch, `AADHI_DATA_PRICE_GAP_WATCH_ENABLED`, and needs the CoinDCX feed.

## A second exchange

The watch can compare several exchanges, but only CoinDCX is connected. WazirX was looked at on 31
December 2026. Its [user agreement](https://s3.ap-south-1.amazonaws.com/wrx-assets/WazirXUserAgreement.pdf?v1=)
allows automation "by way of authorised Application Programming Interface (API) access" (4.1 n), but
bars "any use, redistribution, sale" of data shown on the platform "except as explicitly permitted"
(10.1, 10.2) and access "in order to build a competitive product or service" (4.2 iv). That does not
settle whether we may watch its prices, so it stays out until the owner decides or WazirX agrees in
writing. This is our reading, not legal advice.

## Consequences

- With one exchange the usual gap between two exchanges cannot be seen, only the one between rupee
  and USDT prices. Three pairs cost close to 4%, so we expect the watch to find little.
- The ticker does not say how much is on offer, so even a way that holds up may be worth a few rupees.
  The screen says so.
- A look every minute misses gaps that last seconds. Nobody on this platform could trade those.
