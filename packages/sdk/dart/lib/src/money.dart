import 'decimal.dart';

/// Minor-unit exponents. Keep in step with `aadhi_sdk.money.CURRENCY_EXPONENTS` (Python).
const Map<String, int> currencyExponents = {
  'INR': 2,
  'USD': 2,
  'EUR': 2,
  'GBP': 2,
  'SGD': 2,
  'AED': 2,
  'JPY': 0,
  'USDT': 6,
  'USDC': 6,
  'BTC': 8,
  'ETH': 8,
  'SOL': 8,
  'XRP': 6,
  'BNB': 8,
  'MATIC': 8,
  'DOGE': 8,
  'ADA': 6,
};

const int _defaultExponent = 8;
final RegExp _currency = RegExp(r'^[A-Z0-9]{3,10}$');

int currencyExponent(String currency) => currencyExponents[currency] ?? _defaultExponent;

class CurrencyMismatchError extends ArgumentError {
  CurrencyMismatchError(String a, String b) : super('$a and $b cannot be combined');
}

/// An exact amount in one currency.
class Money implements Comparable<Money> {
  Money(this.amount, this.currency) {
    if (!_currency.hasMatch(currency)) {
      throw ArgumentError.value(currency, 'currency', 'invalid currency code');
    }
  }

  /// Builds from decimal text, for example `Money.parse('1250.50', 'INR')`.
  factory Money.parse(String amount, String currency) => Money(Decimal.parse(amount), currency);

  /// Builds from the wire shape of the contract's Money schema.
  factory Money.fromJson(Map<String, dynamic> json) =>
      Money.parse(json['amount'] as String, json['currency'] as String);

  factory Money.zero(String currency) => Money(Decimal.zero, currency);

  final Decimal amount;
  final String currency;

  Map<String, String> toJson() => {'amount': amount.toString(), 'currency': currency};

  void _same(Money other) {
    if (other.currency != currency) {
      throw CurrencyMismatchError(currency, other.currency);
    }
  }

  Money operator +(Money other) {
    _same(other);
    return Money(amount + other.amount, currency);
  }

  Money operator -(Money other) {
    _same(other);
    return Money(amount - other.amount, currency);
  }

  /// Multiplies by an exact factor (a quantity or a rate). Not rounded.
  Money times(Decimal factor) => Money(amount * factor, currency);

  /// Rounds to the currency's smallest unit, or to [places] decimal places.
  Money round(Rounding rounding, {int? places}) =>
      Money(amount.round(places ?? currencyExponent(currency), rounding), currency);

  List<Money> allocateByWeights(List<Decimal> weights, {int? places}) => [
        for (final share in allocate(amount, weights, places ?? currencyExponent(currency)))
          Money(share, currency),
      ];

  @override
  int compareTo(Money other) {
    _same(other);
    return amount.compareTo(other.amount);
  }

  @override
  bool operator ==(Object other) =>
      other is Money && other.currency == currency && other.amount == amount;

  @override
  int get hashCode => Object.hash(amount, currency);

  @override
  String toString() => '$amount $currency';
}
