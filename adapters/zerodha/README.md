# zerodha adapter

Parsers for files a user exports from Zerodha (tradebook CSV and XLSX). File formats only: no API calls, no credentials, no orders.

| | |
|---|---|
| Work package | WP-05 |
| Kind | `IMPORT` |
| Interface to implement | `aadhi_sdk.adapters.ImportParser` |

Built (WP-05): `read_tradebook` parses a Console tradebook in CSV or XLSX into normalised
rows with an exact quantity and price, UTC time, row number, row checksum and a business
key. `ZerodhaTradebookParser` wraps it in the SDK interface. The format is taken from
Zerodha's published tradebook layout; it will be checked against a real export when one
is supplied.

Adding another broker or exchange means adding a folder next to this one that implements
the same interface. No service changes.
