"""Upstox market data with a read-only token, for the owner's own use (decision record 0096)."""

from aadhi_adapter_upstox.reader import Listed, Quoted, Refused, Unavailable, UpstoxReader

__all__ = ["KIND", "Listed", "Quoted", "Refused", "Unavailable", "UpstoxReader"]

KIND = "MARKET_DATA"
