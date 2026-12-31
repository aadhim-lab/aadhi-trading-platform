# upstox adapter

Reads best bids and asks for shares and futures on NSE and BSE, with the owner's own read-only
Analytics Token. Prices only: no order, account, holding or fund call.

| | |
|---|---|
| Work package | WP-06 |
| Used by | nothing yet. `python -m aadhi_adapter_upstox.check` says what the token can read |
| Decision record | [0096](../../docs/adr/0096-real-share-prices-need-the-owners-own-token.md) |

- One request asks for up to 500 instruments. Upstox allows 2,000 requests in 30 minutes.
- The lists of instruments are public and are read without the token.
- Numbers are read as `Decimal`. A side of the book without a price and a size is empty.
- Built from the published documentation. Nobody has run it against Upstox yet, because that needs
  the owner's token. `platform/server/upstox-token.sh` does so, on the server.
