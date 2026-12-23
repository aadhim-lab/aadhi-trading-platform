/// Exact money and decimal arithmetic for the AADHI apps.
///
/// Money, prices and quantities are never `double`. Behaviour is pinned by
/// `packages/sdk/testdata/money_vectors.json`, which the Python reference and the
/// TypeScript implementation also pass.
library;

export 'src/decimal.dart';
export 'src/money.dart';
