# paper adapter

The simulated venue. The only adapter allowed to accept orders. Fills are generated from market data with spread, slippage, partial fills and latency; nothing leaves the server.

| | |
|---|---|
| Work package | WP-13 |
| Kind | `EXECUTION_SIMULATED` |
| Interface to implement | `aadhi_sdk.adapters.ExecutionVenue` |

Built (WP-13, ADR 0024). `aadhi_adapter_paper.venue.PaperVenue` implements the interface in
memory, with no network client:

- a buy trades at the ask and a sell at the bid; the quoted size limits each fill;
- a market order walks worse prices (`impact_bps` per slice) and then runs out of depth;
- limit, stop and stop-limit orders rest and fill as quotes move (`advance()`);
- DAY, GTC, IOC and FOK are honoured; a stale or missing quote fills nothing;
- a DAY order ends at the close of its session (`aadhi_sdk.calendars`), at midnight UTC in a
  market that never closes; while its calendar cannot be read it waits and does not trade;
- explicit charges follow the schedule `paper-v1` (`estimate_fees`);
- the same orders and quotes give the same fills and execution IDs.

Every order and fill is marked `simulated`.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
