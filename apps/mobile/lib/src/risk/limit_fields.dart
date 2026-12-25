import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;

import '../strings.dart';

enum LimitKind { amount, ratio, count }

/// Every limit of the risk policy, in the order the web app shows them.
enum LimitField {
  order('Largest single order', LimitKind.amount),
  position('Largest position in one instrument', LimitKind.amount),
  exposure('Largest total exposure', LimitKind.amount),
  dailyLoss('Largest loss in one day', LimitKind.amount),
  drawdown('Largest fall from the peak (%)', LimitKind.ratio),
  leverage('Largest leverage (times equity)', LimitKind.ratio),
  concentration('Largest share in one instrument (%)', LimitKind.ratio, optional: true),
  priceCollar('Furthest an order price may be from the market (%)', LimitKind.ratio, optional: true),
  ordersPerMinute('Orders per minute', LimitKind.count, optional: true),
  quoteAge('Oldest price allowed (milliseconds)', LimitKind.count, optional: true),
  volatility('Price movement against a usual day (times)', LimitKind.ratio, optional: true),
  losingStreak('Losing trades in a row before a pause of 24 hours', LimitKind.count, optional: true);

  const LimitField(this.label, this.kind, {this.optional = false});

  final String label;
  final LimitKind kind;
  final bool optional;

  api.Money? _money(api.RiskLimits l) => switch (this) {
    order => l.maxOrderNotional,
    position => l.maxPositionNotional,
    exposure => l.maxGrossExposure,
    dailyLoss => l.maxDailyLoss,
    _ => null,
  };

  /// The value exactly as the server sent it, or null when the platform default applies.
  String? wire(api.RiskLimits l) => switch (this) {
    drawdown => l.maxDrawdownPct,
    leverage => l.maxLeverage,
    concentration => l.maxConcentrationPct,
    priceCollar => l.priceCollarPct,
    ordersPerMinute => l.maxOrdersPerMinute?.toString(),
    quoteAge => l.maxQuoteAgeMs?.toString(),
    volatility => l.maxVolatilityRatio,
    losingStreak => l.maxLosingStreak?.toString(),
    _ => _money(l)?.amount,
  };

  String shown(api.RiskLimits l) {
    final money = _money(l);
    if (money != null) return Strings.money(money);
    final value = wire(l);
    return value == null ? Strings.platformDefault : Strings.amount(value);
  }

  static String clean(String typed) => typed.trim().replaceAll(',', '');

  /// Why the text cannot be sent, or null. An empty field is judged by [complete].
  String? problemWith(String typed) {
    final text = clean(typed);
    if (text.isEmpty) return null;
    if (kind == LimitKind.count) return RegExp(r'^[1-9]\d{0,8}$').hasMatch(text) ? null : Strings.wholeNumber;
    final positive =
        RegExp(r'^(0|[1-9][0-9]*)(\.[0-9]+)?$').hasMatch(text) && !(Decimal.tryParse(text)?.isZero ?? true);
    return positive ? null : Strings.positiveNumber;
  }

  static bool complete(Map<LimitField, String> typed) => values.every((field) {
    final text = typed[field] ?? '';
    return field.problemWith(text) == null && (field.optional || clean(text).isNotEmpty);
  });

  /// Amounts and ratios are sent as the exact text typed. They are never made into a number.
  static api.RiskLimits toWire(Map<LimitField, String> typed, String currency) {
    String text(LimitField f) => clean(typed[f] ?? '');
    String? maybe(LimitField f) => text(f).isEmpty ? null : text(f);
    api.Money money(LimitField f) => api.Money(amount: text(f), currency: currency);
    return api.RiskLimits(
      maxOrderNotional: money(order),
      maxPositionNotional: money(position),
      maxGrossExposure: money(exposure),
      maxDailyLoss: money(dailyLoss),
      maxDrawdownPct: text(drawdown),
      maxLeverage: text(leverage),
      maxConcentrationPct: maybe(concentration),
      priceCollarPct: maybe(priceCollar),
      maxOrdersPerMinute: int.tryParse(text(ordersPerMinute)),
      maxQuoteAgeMs: int.tryParse(text(quoteAge)),
      maxVolatilityRatio: maybe(volatility),
      maxLosingStreak: int.tryParse(text(losingStreak)),
    );
  }
}
