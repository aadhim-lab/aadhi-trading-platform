"""Renderings of a decision's signed events for people: CSV and PDF.

The JSON manifest is the verifiable export. The CSV and PDF show the same events and say
so; they are convenience copies and carry the hashes so they can be matched to the manifest.
"""

from __future__ import annotations

import csv
import io
import textwrap
from collections.abc import Mapping, Sequence
from typing import Any, Final

from aadhi_sdk.canonical import canonical_json

__all__ = ["MEDIA_TYPES", "render_csv", "render_pdf"]

MEDIA_TYPES: Final = {
    "JSON_MANIFEST": "application/json",
    "PDF": "application/pdf",
    "CSV": "text/csv; charset=utf-8",
}
_NOTICE_COLUMN: Final = "sharing_notice"
_CSV_COLUMNS: Final = (
    "sequence", "event_type", "event_time", "knowledge_time", "supersedes_sequence",
    "payload_hash", "previous_hash", "event_hash", "signing_key_id", "signature", "simulated",
)  # fmt: skip
_FORMULA_START: Final = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: Any) -> str:
    text = "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
    # A spreadsheet must never run a cell as a formula.
    return "'" + text if text.startswith(_FORMULA_START) else text


def render_csv(events: Sequence[Mapping[str, Any]], sharing_notice: str | None = None) -> bytes:
    """One row per event. The sharing notice is the first cell of every row, so no row can
    be passed on without it; it is empty for a record that is free to share."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([_NOTICE_COLUMN, *_CSV_COLUMNS, "payload"])
    for event in events:
        row = [_cell(event.get(column)) for column in _CSV_COLUMNS]
        writer.writerow([_cell(sharing_notice), *row, _cell(canonical_json(event["payload"]))])
    return out.getvalue().encode("utf-8")


# A small PDF writer: plain text pages in a built-in font. No dependency, and the same
# input always gives the same bytes.
_PAGE_WIDTH, _PAGE_HEIGHT = 595, 842  # A4 in points
_MARGIN, _FONT_SIZE, _LEADING = 50, 9, 12
_LINES_PER_PAGE: Final = (_PAGE_HEIGHT - 2 * _MARGIN) // _LEADING
_WRAP: Final = 92


def _pdf_text(line: str) -> bytes:
    safe = line.encode("latin-1", "replace").decode("latin-1")
    safe = "".join(ch if 32 <= ord(ch) < 127 or 160 <= ord(ch) <= 255 else "?" for ch in safe)
    for raw, escaped in (("\\", "\\\\"), ("(", "\\("), (")", "\\)")):
        safe = safe.replace(raw, escaped)
    return safe.encode("latin-1")


def _pdf(lines: Sequence[str], header: Sequence[str] = ()) -> bytes:
    """``header`` is repeated at the top of every page."""
    size = _LINES_PER_PAGE - len(header)
    pages = [[*header, *lines[i : i + size]] for i in range(0, len(lines), size)] or [[*header]]
    objects: list[bytes] = []
    page_ids = [4 + 2 * index for index in range(len(pages))]
    kids = b" ".join(b"%d 0 R" % page_id for page_id in page_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(pages))
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"
    )
    for index, page in enumerate(pages):
        body = b"BT /F1 %d Tf %d TL %d %d Td\n" % (
            _FONT_SIZE, _LEADING, _MARGIN, _PAGE_HEIGHT - _MARGIN,
        )  # fmt: skip
        body += b"".join(b"(" + _pdf_text(line) + b") Tj T*\n" for line in page) + b"ET"
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
            b"/Resources << /Font << /F1 3 0 R >> >> >>"
            % (_PAGE_WIDTH, _PAGE_HEIGHT, page_ids[index] + 1)
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + content + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _wrapped(text: str, indent: str = "") -> list[str]:
    return textwrap.wrap(
        text, _WRAP, initial_indent=indent, subsequent_indent=indent, break_long_words=True
    ) or [indent]


def render_pdf(
    passport: Mapping[str, Any],
    manifest: Mapping[str, Any],
    *,
    product_name: str = "",
    legal_notice: str = "",
    sharing_notice: str | None = None,
) -> bytes:
    """A readable copy of the Passport and its events. A sharing notice is printed at the
    top of every page."""
    title = f"{product_name} Trade Decision Passport".strip()
    lines: list[str] = [title, "SIMULATED: no real order was placed and no real money moved.", ""]
    if legal_notice:
        lines += [*_wrapped(legal_notice), ""]
    summary = [
        ("Decision", passport["decision_id"]),
        ("Decision code", passport["decision_code"]),
        ("Reason codes", ", ".join(passport["reason_codes"]) or "none recorded yet"),
        ("Reason", passport["plain_reason"]),
        ("Decision time (UTC)", passport["decision_time_utc"]),
        ("Data as of (UTC)", passport["data_as_of"]),
        ("Instrument", passport["instrument_id"]),
        ("Account reference", passport["account_ref"]),
        ("Strategy version", passport["strategy_version"]),
        ("Policy version", passport["policy_version"]),
        ("Mode", passport["mode"]),
        ("Reconciliation", passport["reconciliation_status"]),
        ("Candidate hash", passport["candidate_hash"]),
        ("Head hash", manifest["head_hash"]),
        ("Manifest signing key", manifest["signing_key_id"]),
        ("Exported at (UTC)", manifest["exported_at"]),
    ]
    for label, value in summary:
        lines += _wrapped(f"{label}: {value}")
    lines += ["", "Values that are absent, and why:"]
    lines += [f"  {a['field']}: {a['reason']}" for a in passport["absences"]] or ["  none"]
    lines += ["", "Signed events, in order:"]
    for event in manifest["events"]:
        lines += [
            "",
            f"#{event['sequence']} {event['event_type']}",
            f"  event time     {event['event_time']}",
            f"  knowledge time {event['knowledge_time']}",
            f"  event hash     {event['event_hash']}",
            f"  previous hash  {event['previous_hash'] or 'none (first event)'}",
            f"  signing key    {event['signing_key_id']}",
        ]
        lines += _wrapped("payload " + canonical_json(event["payload"]), "  ")
    lines += [
        "",
        *_wrapped(
            "This page is a copy for reading. The JSON manifest of the same export is the "
            "record that can be verified: check it against the published signing keys."
        ),
    ]
    header = [*_wrapped(sharing_notice.upper()), ""] if sharing_notice else []
    return _pdf(lines, header)
