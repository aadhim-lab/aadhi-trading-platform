# 0075. The numbers of the guided strategies are provisional until their source is settled

Status: Accepted, 28 December 2026

Adds to records 0073 and 0074. It changes no rule and no number.

## Context

The lengths, the sizing and the stop of the two guided strategies (records 0073 and 0074) were
chosen on Binance's public daily price files, outside the platform. Those files were taken as
free to use. Their terms were read only afterwards, on 28 December 2026. They license the files
for non-commercial use, allow "algorithmic historical backtesting for purely personal
non-production research", and forbid building them into commercial financial products. Choosing
the settings of a product on them is not clearly inside that.

The platform's own source of rupee prices is no way round it. CoinDCX's API terms forbid
passing on its market data and also "data, charts, analytics, research, or other works based
on" it to any third party. Record 0044 reads this as allowing one person's own use in their own
workspace and nothing more.

No price file of either exchange is or was in the repository or in the product. What the
product carries are the two templates and their numbers. The repository is public, and records
0073 and 0074 hold tables of results worked out from Binance's files. Whether those tables stay
is the owner's decision. A removal would not take them out of the history of the repository.

## Decision

- **The numbers count as provisional.** The tables of records 0073 and 0074 are no evidence to
  put before testers or customers, and nothing new is measured on Binance's files. The copies
  used for the measurements are deleted.
- **The owner's own guided start is the measurement on rupee prices.** In the owner's personal
  workspace it tests the same strategies on CoinDCX prices (record 0053). Its results stay in
  that workspace and are not copied into a record, a test or a default.
- **Settings for other people need a source whose terms cover it**: a data licence (V3-07.01),
  an exchange's written permission, or data that is free for this use. When there is one, the
  settings are chosen again on it, by the method of record 0073, and every variant tried since
  version 3 is counted. If the results differ, the new settings replace the old ones in a new
  rules version.
- **It is on the release register** (`docs/tracker/release.yaml`) as an open legal issue, to be
  settled by a person before anyone outside the owner's workspace relies on these strategies.
- **Until then other people get generated prices only** (record 0015), on which the research
  check lets no strategy through. A practice bot, where a person asks for one, still runs the
  provisional numbers, which is why the issue names a requirement of the beta.
- **A way that needs no licence** is open: numbers taken from long published conventions or
  chosen on generated prices, in a new rules version, with everything tried still counted.

## What else was measured, and failed

For the record of what was tried, with the caution above for everything on coins:

- **Longer history, mixes of strategies and lower fees**, on the coin prices named above. None
  held once the strategies tried are counted. Their figures are left out of this record on
  purpose. For the count of attempts: 22 mixes, three lengths of history and one lower fee.
- **Currencies.** Both strategies, unchanged, on seven currencies against the rupee, 2000 to
  2023, from the European Central Bank's reference rates (free reuse with the source named;
  Source: ECB statistics). Both lost after costs: about 8 to 9 percent with the cost model for
  shares, 32 to 43 percent with the one for coins, while holding gained about 80 percent. The
  years after 2023 were not looked at. This counts as four more variants tried.
- **Not measured:** gold, share indexes and any of them together with coins. No free daily
  source was found whose terms clearly cover it.

This is past data in simulation and says nothing about what any rule will do.

## Consequences

- The tables of records 0073 and 0074 must not be quoted to testers or customers.
- A later choice of settings counts at least 20 from version 3, 2 from version 4 and the
  variants above as tried.
- Reading an exchange's terms is our reading, not legal advice.
