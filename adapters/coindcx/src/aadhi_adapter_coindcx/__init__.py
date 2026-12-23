"""Crypto prices from public endpoints, for our own testers only until written permission exists to show them to others. Prices only: this adapter has no order, account or key handling."""

from aadhi_adapter_coindcx.feed import VENUE, CoinDCXFeed, FeedUnavailable, Settings

ADAPTER = "coindcx"
KIND = "MARKET_DATA"
__version__ = "0.1.0"

__all__ = ["ADAPTER", "KIND", "VENUE", "CoinDCXFeed", "FeedUnavailable", "Settings"]
