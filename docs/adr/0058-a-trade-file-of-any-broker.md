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
- **What can be read two ways is asked or refused.** 03/11/2026 waits until the person says which
  of day, month and year comes first, and so does any date with a two-digit year. A comma is read
  only where it groups digits, so 2331,50 is refused. The preview shows the first rows as they were
  understood.
- **A row is recognised by its own text.** The key is the whole row as the file holds it, and
  nothing a person chose is in it. So the same file with a corrected mapping corrects the trades
  already recorded, whatever was wrong, and the ledger reverses and books them again. A row that
  the new reading leaves out keeps the trade it has, and the preview says so.
- **A trade is found in another file by its number.** The same trade number, instrument and day is
  the same trade, also when a running balance next to it differs or one file is a Zerodha
  tradebook. It keeps its key, so it has one history, and it is on record which trade the row of
  the second file stands for.
- **An order that was not filled is no trade.** Where the file has a status, only rows that say
  they are complete are read, and the filled quantity is suggested before the ordered one.
- **A share is found by its ISIN.** A file without one is matched by symbol against the instrument
  list, and for what is left the person may give the ISIN. A name alone is never guessed at.
- **The same safety as before.** One reader opens every file, under the same limits, and an import
  still never places an order.

## Consequences

- Prices are in rupees only, and the form says so. A file is refused where a heading or a cell
  names another currency, and so is a pair such as BTCUSDT. Where nothing names it, it cannot be
  told.
- Charges in a file are not read; the platform goes on estimating them.
- A file without trade numbers, but with a running number or balance, has different rows in every
  export. Two such files over the same days add the trades of those days twice. The user guide
  says to choose the trade number, or files whose dates do not overlap.
- Two rows that are the same to the letter in files of two brokers count as one trade when both go
  to one account. An account is meant for one broker.
- Nothing can take a trade out of the books, only replace it. So when an overlapping file is first
  read wrongly and then corrected, its row turns out to be a trade that is already there, and the
  wrong one cannot be withdrawn. The row is refused, and the preview names it.
- Two files may each have a trade of the same number on different days. Read with the wrong date
  order, one of them is taken for the other. Correcting it makes a different trade of the one that
  both stood for. The preview says so, and adding the other file again brings its trade back.
- A partly filled and then cancelled order is left out, and listed.
- A release from before this cannot read an import that carries a mapping. The trades themselves
  are not affected.
