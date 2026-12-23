"""The simulated venue. The only adapter allowed to accept orders. Fills are generated from market data with spread, slippage, partial fills and latency; nothing leaves the server."""

ADAPTER = "paper"
KIND = "EXECUTION_SIMULATED"
__version__ = "0.1.0"
