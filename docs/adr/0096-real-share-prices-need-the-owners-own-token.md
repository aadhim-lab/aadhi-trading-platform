# 0096. Real share and futures prices come with the owner's own read-only token

Status: Accepted, 31 December 2026

## Context

The owner wants price gaps watched for shares and futures too: the same share on NSE and BSE, and a
share against its future. No licence for exchange data exists (ADR 0015). Upstox lets the holder of an
account use its market data ([policy](https://upstox.com/developer/api-documentation/api-usage-policy))
"for your own private use only", paper trading included, and forbids showing it to other users of a
platform, free or paid. Its [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/)
is free, lasts a year and can only read: it cannot place, change or cancel an order.

## Decision

- **The token is the owner's, and so are the prices.** They may be shown to the owner's personal
  workspace only, under the permission of ADR 0044, never to another person.
- **It is entered on the server** with `platform/server/upstox-token.sh`: typed unseen, tried, and
  saved as a secret file only when Upstox accepted it. It is never in the repository, a chat, a
  command line or a log.
- **Only a read-only token is saved.** Upstox's ordinary token also reads quotes, but it can place
  orders, and it ends the next morning. A token that ends within a week, or whose end can't be read,
  is not used and not sent anywhere.
- **First we ask what it can read.** Upstox's pages do not say clearly that BSE and futures quotes
  are included. The command prints counts and ages for NSE and BSE shares and futures, and no price.
  What is built next depends on that.
- **The adapter only reads.** It knows two addresses, the quotes and the public lists of instruments.
  It has no order, account or holding call.
- **Watching only.** Simulated orders at real share prices stay refused until a lawyer confirms them
  (ADR 0033).

WazirX, left open in ADR 0095, is not used: the owner decided so on 31 December 2026.

Coinbase is not used either. Its [market data terms](https://www.coinbase.com/legal/market_data)
(7 August 2026, section 3, point 5) forbid using its data to develop, validate or improve any
"algorithm" or "other automated system", and this watch tests rules for a bot.

## Consequences

- The owner has to open an account, and to make a new token once a year.
- Nothing uses the saved token yet.
- This is our reading of the terms, not legal advice.
