"""Parsers for files a user exports from Zerodha (tradebook CSV and XLSX). File formats only: no API calls, no credentials, no orders."""

ADAPTER = "zerodha"
KIND = "IMPORT"
__version__ = "0.1.0"

from aadhi_adapter_zerodha.tradebook import (  # noqa: E402
    FileRejected,
    InstrumentLookup,
    Limits,
    TradebookFile,
    TradebookRow,
    ZerodhaTradebookParser,
    cell_text,
    read_table,
    read_tradebook,
)

__all__ = [
    "ADAPTER",
    "KIND",
    "FileRejected",
    "InstrumentLookup",
    "Limits",
    "TradebookFile",
    "TradebookRow",
    "ZerodhaTradebookParser",
    "cell_text",
    "read_table",
    "read_tradebook",
]
