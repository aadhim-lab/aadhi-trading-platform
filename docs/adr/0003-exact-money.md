# 0003. Money is exact

Status: Accepted, 23 December 2026

## Context

Version 3.0 sections 10.1 and 13.2 require fixed-point decimals with currency for every
price, quantity and amount. Floating point makes ledgers fail to balance and makes two
clients show different totals.

## Decision

- On the wire every price, quantity and amount is a plain decimal string
  (`DecimalString`): no exponent, no JSON number. Amounts of money carry a currency (`Money`).
- In Python the type is `decimal.Decimal`, wrapped by `aadhi_sdk.money.Money`. A `float` is
  refused at every entry point, including model validation and arithmetic.
- In TypeScript and Dart the type is an integer coefficient and a scale on `BigInt`
  (`@aadhi/sdk`, `aadhi_sdk`). The generated Dart client maps decimals to `String`; the
  generator fails if a `double` appears.
- Rounding is always explicit: the caller names the step and one of six modes. Nothing
  rounds by default.
- The three implementations are pinned to the same behaviour by one committed vector file,
  `packages/sdk/testdata/money_vectors.json`, generated from the Python reference.
- Splitting an amount uses `allocate`, which never creates or loses a unit.

## Consequences

- No third-party decimal dependency in the clients.
- Calculations that need irrational results (volatility, Sharpe) may use floats internally
  in research code, but must convert to a decimal with stated rounding before the value is
  stored, compared with a limit or shown. Money, quantities and limits never pass through a
  float.
