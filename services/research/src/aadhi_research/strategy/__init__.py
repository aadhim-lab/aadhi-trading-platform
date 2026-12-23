"""Strategy SDK and no-code builder (WP-14).

A strategy is data, not code: a typed specification (``spec``) that fixed, reviewed code
(``builtin``) interprets. Nothing a user or an AI writes is ever executed, so a strategy
cannot reach the network, a credential or an order endpoint (Version 3.0 section 8.1).
"""

SDK_VERSION = "strategy-sdk@1.0.0"

__all__ = ["SDK_VERSION"]
