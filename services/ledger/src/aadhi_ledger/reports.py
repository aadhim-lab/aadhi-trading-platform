"""Report files: trade journal, gains and losses, accounting journal and ledger entries.

A report is generated once, from the ledger as it stood at that moment, and stored. What is
downloaded later is that stored file, byte for byte, so a report never changes under the
person holding it. The same rows are written as CSV or as JSON.

The CSV starts with ``#`` lines that say what the file covers. Text cells that a spreadsheet
would read as a formula are neutralised (a leading ``'``), because a symbol or note that
starts with ``=`` must not run in the reader's spreadsheet.

The gains and losses report supports a tax computation. It is not one.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.money import to_wire

from aadhi_ledger.book import Closure
from aadhi_ledger.store import TradeRecord

__all__ = [
    "NOTICES",
    "Table",
    "entries_table",
    "journal_table",
    "pnl_table",
    "render",
    "trades_table",
]

SCHEMA_VERSION = 1
NOTICES = {
    "PNL": (
        "Gains and losses computed from the recorded trades. Fees are not included. "
        "Supports a tax computation; it is not a tax determination."
    ),
    "TRADES": "Trades as recorded. Imported trades are the user's own file and are not broker-verified.",
    "JOURNAL": "Accounting journal. Debits equal credits in every posting group.",
    "LEDGER": "Ledger entries. Entries are never edited; a correction is a reversal and a new entry.",
}


@dataclass(frozen=True, slots=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _in_period(moment: datetime, start: datetime | None, end: datetime | None) -> bool:
    return (start is None or moment >= start) and (end is None or moment < end)


def trades_table(
    trades: Iterable[TradeRecord],
    superseded: set[str],
    start: datetime | None,
    end: datetime | None,
) -> Table:
    columns = (
        "executed_at", "trade_id", "instrument_id", "side", "quantity", "price", "currency",
        "contract_multiplier", "value", "fees", "source", "source_confidence", "simulated",
        "broker_trade_id", "broker_order_id", "order_id", "status", "supersedes",
    )  # fmt: skip
    rows = []
    for t in sorted(trades, key=lambda t: (t.executed_at, t.ordinal, t.trade_id)):
        if not _in_period(t.executed_at, start, end):
            continue
        fees = sum((amount for _, amount in t.fees), Decimal(0))
        rows.append(
            (
                _time(t.executed_at), t.trade_id, t.instrument_id, t.side.value,
                to_wire(t.quantity), to_wire(t.price), t.currency, to_wire(t.multiplier),
                to_wire(t.quantity * t.price * t.multiplier), to_wire(fees), t.source_type,
                t.source_confidence.value, "true" if t.simulated else "false",
                t.broker_trade_id or "", t.broker_order_id or "", t.order_id or "",
                "SUPERSEDED" if t.trade_id in superseded else "EFFECTIVE", t.supersedes or "",
            )
        )  # fmt: skip
    return Table(columns, tuple(rows))


def pnl_table(closures: Iterable[Closure], start: datetime | None, end: datetime | None) -> Table:
    columns = (
        "closed_at", "instrument_id", "direction", "quantity", "opened_at", "cost", "proceeds",
        "gain_or_loss", "currency", "holding_days", "opening_trade_id", "closing_trade_id",
    )  # fmt: skip
    rows = []
    for c in sorted(closures, key=lambda c: (c.closed_at, c.instrument_id, c.opened_at)):
        if not _in_period(c.closed_at, start, end):
            continue
        # Whole days between the two calendar dates in UTC; a tax regime's own day count
        # (for example by Indian date) is for the tax computation to apply.
        days = (c.closed_at.astimezone(UTC).date() - c.opened_at.astimezone(UTC).date()).days
        rows.append(
            (
                _time(c.closed_at), c.instrument_id, "LONG" if c.long else "SHORT",
                to_wire(c.quantity), _time(c.opened_at), to_wire(c.cost), to_wire(c.proceeds),
                to_wire(c.pnl), c.currency, str(abs(days)), c.opening_trade_id, c.closing_trade_id,
            )
        )  # fmt: skip
    return Table(columns, tuple(rows))


def _entry_row(e: models.LedgerEntry) -> tuple[str, ...]:
    debit = e.direction.value == "DEBIT"
    return (
        _time(e.effective_at or e.posted_at), _time(e.posted_at), e.posting_group_id, e.entry_id,
        e.ledger_account, to_wire(e.amount.amount) if debit else "",
        "" if debit else to_wire(e.amount.amount), e.amount.currency, e.source_type.value,
        e.source_id, e.instrument_id or "", e.reverses_entry_id or "",
        "true" if e.simulated else "false",
    )  # fmt: skip


_ENTRY_COLUMNS = (
    "effective_at", "posted_at", "posting_group_id", "entry_id", "ledger_account", "debit",
    "credit", "currency", "source_type", "source_id", "instrument_id", "reverses_entry_id",
    "simulated",
)  # fmt: skip


def _period_entries(
    entries: Iterable[models.LedgerEntry], start: datetime | None, end: datetime | None
) -> list[models.LedgerEntry]:
    return [e for e in entries if _in_period(e.effective_at or e.posted_at, start, end)]


def entries_table(
    entries: Sequence[models.LedgerEntry], start: datetime | None, end: datetime | None
) -> Table:
    """Entries in the order they were posted."""
    return Table(_ENTRY_COLUMNS, tuple(_entry_row(e) for e in _period_entries(entries, start, end)))


def journal_table(
    entries: Sequence[models.LedgerEntry], start: datetime | None, end: datetime | None
) -> Table:
    """Entries grouped by posting group, in order of when the trade happened."""
    chosen = _period_entries(entries, start, end)
    first_seen = {e.posting_group_id: n for n, e in reversed(list(enumerate(chosen)))}
    chosen.sort(key=lambda e: (e.effective_at or e.posted_at, first_seen[e.posting_group_id]))
    return Table(_ENTRY_COLUMNS, tuple(_entry_row(e) for e in chosen))


def price_sources(table: Table, by_instrument: dict[str, str]) -> list[str]:
    """Codes of the restricted price providers behind the rows of ``table``.

    ``by_instrument`` names the provider of each instrument that has one. A row counts when
    it is about such an instrument, so a report of a period without one carries no line.
    """
    if not by_instrument or "instrument_id" not in table.columns:
        return []
    column = table.columns.index("instrument_id")
    return sharing.sources(by_instrument.get(row[column]) for row in table.rows)


def _safe(cell: str) -> str:
    """Stop a spreadsheet treating text as a formula. Plain numbers are left alone."""
    if cell[:1] in ("=", "+", "@", "\t", "\r") or (cell[:1] == "-" and not _is_number(cell)):
        return "'" + cell
    return cell


def _is_number(cell: str) -> bool:
    try:
        Decimal(cell)
    except ArithmeticError:
        return False
    return True


def render(
    report: models.Report, table: Table, *, cost_basis_method: str, simulated: bool
) -> bytes:
    """The report file in the format the report asks for (CSV or JSON)."""
    kind = report.kind.value
    schema = f"aadhi.report.{kind.lower()}/v{SCHEMA_VERSION}"
    generated = _time(report.created_at)
    if report.format.value == "JSON":
        document = {
            "schema": schema,
            "report_id": report.report_id,
            "kind": kind,
            "account_id": report.account_id,
            "from": _time(report.from_) if report.from_ else None,
            "to": _time(report.to) if report.to else None,
            "generated_at": generated,
            "cost_basis_method": cost_basis_method,
            "notice": NOTICES[kind],
            "price_sources": list(report.price_sources or []),
            "sharing_notice": report.sharing_notice,
            "columns": list(table.columns),
            "rows": [list(row) for row in table.rows],
            "simulated": simulated,
        }
        return json.dumps(document, indent=1, ensure_ascii=False).encode("utf-8")
    out = io.StringIO(newline="")
    header = [
        ("Report", schema),
        ("Report ID", report.report_id),
        ("Account", report.account_id or ""),
        ("From", _time(report.from_) if report.from_ else "the first record"),
        ("To", _time(report.to) if report.to else "the last record"),
        ("Generated", generated),
        ("Cost basis", cost_basis_method),
        ("Simulated", "yes" if simulated else "no"),
        ("Rows", str(len(table.rows))),
        ("Notice", NOTICES[kind]),
    ]
    if report.sharing_notice:
        header.append(("Sharing", report.sharing_notice))
    for name, value in header:
        out.write(f"# {name}: {value}\r\n")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(table.columns)
    for row in table.rows:
        writer.writerow([_safe(cell) for cell in row])
    return out.getvalue().encode("utf-8")
