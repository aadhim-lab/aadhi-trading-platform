# 0006. Live trading is locked off in code

Status: Accepted, 23 December 2026

## Context

The owner requires live execution to stay disabled until broker, exchange, regulatory,
security and independent risk-validation approvals exist. Version 3.0 section 30 further
requires that live Indian retail automation run in broker-controlled hosting, which this
platform's server is not.

## Decision

- `aadhi_sdk.safety.LIVE_TRADING_ENABLED` is the literal `False`. It is not read from the
  environment, a file, a database or an API.
- The only execution venue is `PAPER`, implemented in `adapters/paper`.
- The modes `ASSISTED` and `AUTONOMOUS` exist in the contract, because the product is
  designed for them, and are refused with `LIVE_TRADING_DISABLED`.
- `coindcx` and `zerodha` adapters are prices-only and file-formats-only. They hold no
  order, account or key handling.
- `tests/guards/test_no_live_trading.py` fails the build if a real order endpoint, a broker
  trading SDK, a second assignment of the lock, or an execution venue outside the paper
  adapter appears anywhere in the repository.
- Research, replay, passport, ingress, tca, data, ledger and control code may not import the
  order manager or the paper adapter.

## Consequences

- Turning live trading on cannot happen by configuration or by accident. It takes a
  reviewed code change, a new decision record that cites the approvals, and deployment to
  the approved origin.
- Every response carries `X-Aadhi-Simulated: true` and every result schema carries
  `simulated`.
