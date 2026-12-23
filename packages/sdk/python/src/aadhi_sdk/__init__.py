"""Shared building blocks for AADHI Quant AI services.

Every service imports money, IDs, hashing, event envelopes, errors and the service
factory from here, so those behaviours exist once and are tested once.
"""

from aadhi_sdk.money import Money, Rounding, to_decimal

__all__ = ["Money", "Rounding", "to_decimal"]
__version__ = "0.1.0"
