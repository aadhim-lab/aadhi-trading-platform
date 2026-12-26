# 0058. A trade file of any broker is read by the columns a person chooses

Status: Accepted

## Context

Imports read one format, the Zerodha tradebook. Everybody else had no way to bring in their own
history, and with it no costs, no holdings and no journal of real trades. Brokers and exchanges
write their files in many shapes, which change without notice, so one parser for each is never
finished.

## Decision

- **A person says which column is which.** `POST /v1/imports/columns` finds the row of headings
  and suggests a meaning for each column, by a fixed list of headings. It stores nothing. The
  person checks the suggestion and sends it back as an `ImportMapping` with the file. The mapping
  is kept with the import, so it is on record how every row was read.
- **What can be read two ways is asked.** 03/11/2026 is refused until the person says whether the
  day or the month comes first. The preview shows the first rows as they were understood.
- **A trade is recognised by what the file says, not by how it was read.** The key is the broker's
  name, the trade number and the date as written, or the whole row where there is no number. So
  the same file with a corrected mapping corrects the trades already recorded, and the ledger
  reverses and books them again. Another broker name or another column of trade numbers would
  break that, so a file already added is then refused.
- **A share is found by its ISIN.** A file without one is matched by symbol against the instrument
  list, and for what is left the person may give the ISIN. A name alone is never guessed at.
- **The same safety as before.** One reader opens every file, under the same limits, and an import
  still never places an order.

## Consequences

- Prices are in rupees only, and the form says so. A file in another currency is refused where the
  cells name it and cannot be told apart where they do not.
- Charges in a file are not read; the platform goes on estimating them.
- The same trades sent once as a Zerodha tradebook and once in a different file of the same broker
  are two sets of trades. Only the very same file is recognised across the two ways.
- A release from before this cannot read an import that carries a mapping. The trades themselves
  are not affected.
