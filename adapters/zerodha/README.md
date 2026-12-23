# zerodha adapter

Parsers for files a user exports from Zerodha (tradebook CSV and XLSX). File formats only: no API calls, no credentials, no orders.

| | |
|---|---|
| Work package | WP-05 |
| Kind | `IMPORT` |
| Interface to implement | `aadhi_sdk.adapters.ImportParser` |

Foundation only: the package exists so the workspace, pipeline and ownership are settled.
WP-05 implements the interface and its capability manifest.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
