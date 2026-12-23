/// Rounding modes shared by Python, TypeScript and Dart.
enum Rounding {
  halfEven('HALF_EVEN'),
  halfUp('HALF_UP'),
  down('DOWN'),
  up('UP'),
  floor('FLOOR'),
  ceiling('CEILING');

  const Rounding(this.wire);

  /// Name used in the shared test vectors and in configuration.
  final String wire;

  static Rounding fromWire(String value) =>
      Rounding.values.firstWhere((mode) => mode.wire == value);
}

final RegExp _plainDecimal = RegExp(r'^-?(0|[1-9][0-9]*)(\.[0-9]+)?$');
const int _maxLength = 40;

BigInt _pow10(int exponent) => BigInt.from(10).pow(exponent);

/// Divides two integers and rounds the exact quotient to an integer.
BigInt _divideRounded(BigInt numerator, BigInt denominator, Rounding rounding) {
  if (denominator == BigInt.zero) {
    throw ArgumentError('division by zero');
  }
  if (denominator.isNegative) {
    numerator = -numerator;
    denominator = -denominator;
  }
  final negative = numerator.isNegative;
  final magnitude = numerator.abs();
  final quotient = magnitude ~/ denominator;
  final remainder = magnitude.remainder(denominator);
  if (remainder == BigInt.zero) {
    return negative ? -quotient : quotient;
  }
  final twice = remainder * BigInt.two;
  final bool awayFromZero = switch (rounding) {
    Rounding.down => false,
    Rounding.up => true,
    Rounding.floor => negative,
    Rounding.ceiling => !negative,
    Rounding.halfUp => twice >= denominator,
    Rounding.halfEven => twice > denominator || (twice == denominator && quotient.isOdd),
  };
  final rounded = awayFromZero ? quotient + BigInt.one : quotient;
  return negative ? -rounded : rounded;
}

/// An exact decimal: an integer [coefficient] and a [scale].
/// `1250.50` is coefficient 125050, scale 2.
class Decimal implements Comparable<Decimal> {
  const Decimal._(this.coefficient, this.scale);

  final BigInt coefficient;
  final int scale;

  static final Decimal zero = Decimal._(BigInt.zero, 0);

  /// Reads a plain decimal string such as `1250.50`. Exponents, signs other than a leading
  /// minus, spaces and separators are refused.
  factory Decimal.parse(String text) {
    if (text.length > _maxLength || !_plainDecimal.hasMatch(text)) {
      throw FormatException("expected a plain decimal string such as '1250.50'", text);
    }
    final dot = text.indexOf('.');
    final scale = dot == -1 ? 0 : text.length - dot - 1;
    return Decimal._(BigInt.parse(text.replaceFirst('.', '')), scale);
  }

  factory Decimal.fromBigInt(BigInt value) => Decimal._(value, 0);

  factory Decimal.fromInt(int value) => Decimal._(BigInt.from(value), 0);

  static bool isValid(String text) => text.length <= _maxLength && _plainDecimal.hasMatch(text);

  static Decimal? tryParse(String text) => isValid(text) ? Decimal.parse(text) : null;

  static (BigInt, BigInt, int) _align(Decimal a, Decimal b) {
    final scale = a.scale > b.scale ? a.scale : b.scale;
    return (
      a.coefficient * _pow10(scale - a.scale),
      b.coefficient * _pow10(scale - b.scale),
      scale,
    );
  }

  Decimal operator +(Decimal other) {
    final (a, b, scale) = _align(this, other);
    return Decimal._(a + b, scale);
  }

  Decimal operator -(Decimal other) {
    final (a, b, scale) = _align(this, other);
    return Decimal._(a - b, scale);
  }

  /// Exact product. The scale is the sum of both scales; nothing is rounded.
  Decimal operator *(Decimal other) =>
      Decimal._(coefficient * other.coefficient, scale + other.scale);

  Decimal operator -() => Decimal._(-coefficient, scale);

  /// Quotient rounded to [places] decimal places with a named rounding mode.
  Decimal divide(Decimal other, int places, Rounding rounding) {
    if (places < 0) {
      throw ArgumentError.value(places, 'places', 'must not be negative');
    }
    final numerator = coefficient * _pow10(other.scale + places);
    final denominator = other.coefficient * _pow10(scale);
    return Decimal._(_divideRounded(numerator, denominator, rounding), places);
  }

  /// Rounds to a multiple of [step] (a tick size or lot size).
  Decimal quantizeToStep(Decimal step, Rounding rounding) {
    if (step.coefficient <= BigInt.zero) {
      throw ArgumentError('step must be positive');
    }
    final numerator = coefficient * _pow10(step.scale);
    final denominator = step.coefficient * _pow10(scale);
    final units = _divideRounded(numerator, denominator, rounding);
    return Decimal._(units * step.coefficient, step.scale);
  }

  Decimal round(int places, Rounding rounding) => divide(Decimal.fromInt(1), places, rounding);

  Decimal abs() => Decimal._(coefficient.abs(), scale);

  bool get isZero => coefficient == BigInt.zero;

  bool get isNegative => coefficient.isNegative;

  @override
  int compareTo(Decimal other) {
    final (a, b, _) = _align(this, other);
    return a.compareTo(b);
  }

  bool operator <(Decimal other) => compareTo(other) < 0;

  bool operator <=(Decimal other) => compareTo(other) <= 0;

  bool operator >(Decimal other) => compareTo(other) > 0;

  bool operator >=(Decimal other) => compareTo(other) >= 0;

  /// Equal when the values are equal, whatever their scale: 1.0 equals 1.00.
  @override
  bool operator ==(Object other) => other is Decimal && compareTo(other) == 0;

  @override
  int get hashCode {
    var c = coefficient;
    var s = scale;
    final ten = BigInt.from(10);
    while (s > 0 && c.remainder(ten) == BigInt.zero) {
      c = c ~/ ten;
      s -= 1;
    }
    return Object.hash(c, s);
  }

  /// Plain decimal string: no exponent, scale preserved, no negative zero.
  @override
  String toString() {
    final digits = coefficient.abs().toString().padLeft(scale + 1, '0');
    final whole = digits.substring(0, digits.length - scale);
    final fraction = scale > 0 ? '.${digits.substring(digits.length - scale)}' : '';
    return '${coefficient.isNegative ? '-' : ''}$whole$fraction';
  }

  String toJson() => toString();
}

/// Splits [amount] in proportion to [weights] without losing or creating a unit of
/// 10^-[places]. Shares are rounded down and the remainder goes, one unit at a time, to
/// the largest fractional remainders (ties to the earlier share).
List<Decimal> allocate(Decimal amount, List<Decimal> weights, int places) {
  if (weights.isEmpty || weights.any((w) => w.isNegative) || weights.every((w) => w.isZero)) {
    throw ArgumentError('weights must be non-negative and not all zero');
  }
  if (amount.scale > places &&
      amount.coefficient.remainder(_pow10(amount.scale - places)) != BigInt.zero) {
    throw ArgumentError('amount has more decimal places than the allocation unit');
  }
  final signedUnits = amount.scale > places
      ? amount.coefficient ~/ _pow10(amount.scale - places)
      : amount.coefficient * _pow10(places - amount.scale);
  final negative = signedUnits.isNegative;
  final units = signedUnits.abs();
  final weightScale = weights.map((w) => w.scale).reduce((a, b) => a > b ? a : b);
  final scaled = [for (final w in weights) w.coefficient * _pow10(weightScale - w.scale)];
  final weightSum = scaled.reduce((a, b) => a + b);
  final shares = [for (final w in scaled) (units * w) ~/ weightSum];
  final remainders = [for (final w in scaled) (units * w).remainder(weightSum)];
  var leftover = units - shares.reduce((a, b) => a + b);
  final order = List<int>.generate(weights.length, (i) => i)
    ..sort((a, b) {
      final byRemainder = remainders[b].compareTo(remainders[a]);
      return byRemainder != 0 ? byRemainder : a.compareTo(b);
    });
  for (final index in order) {
    if (leftover == BigInt.zero) break;
    shares[index] += BigInt.one;
    leftover -= BigInt.one;
  }
  return [for (final share in shares) Decimal._(negative ? -share : share, places)];
}
