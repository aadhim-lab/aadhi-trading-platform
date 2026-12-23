# paper adapter

The simulated venue. The only adapter allowed to accept orders. Fills are generated from market data with spread, slippage, partial fills and latency; nothing leaves the server.

| | |
|---|---|
| Work package | WP-13 |
| Kind | `EXECUTION_SIMULATED` |
| Interface to implement | `aadhi_sdk.adapters.ExecutionVenue` |

Foundation only: the package exists so the workspace, pipeline and ownership are settled.
WP-13 implements the interface and its capability manifest.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
