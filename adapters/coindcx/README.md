# coindcx adapter

Crypto prices from public endpoints, for our own testers only until written permission exists to show them to others. Prices only: this adapter has no order, account or key handling.

| | |
|---|---|
| Work package | WP-06 |
| Kind | `MARKET_DATA` |
| Interface to implement | `aadhi_sdk.adapters.MarketDataAdapter` |

Foundation only: the package exists so the workspace, pipeline and ownership are settled.
WP-06 implements the interface and its capability manifest.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
