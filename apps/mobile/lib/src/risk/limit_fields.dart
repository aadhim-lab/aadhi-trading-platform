import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;

import '../strings.dart';

enum LimitKind {
  amount,
  ratio,
  count,

  /// A part of the total exposure limit, in percent. Left out, only the total limit applies.
  share,
}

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
  losingStreak('Losing trades in a row before a pause of 24 hours', LimitKind.count, optional: true),
  venueShare('Any one market place (%)', LimitKind.share, optional: true),
  classShare('Any one kind of market (%)', LimitKind.share, optional: true),
  currencyShare('Any one currency (%)', LimitKind.share, optional: true),
  strategyShare('Any one strategy (%)', LimitKind.share, optional: true),
  togetherShare('Positions that move together (%)', LimitKind.share, optional: true);

  const LimitField(this.label, this.kind, {this.optional = false});

  final String label;
  final LimitKind kind;
  final bool optional;

  api.Money? _money(api.RiskPolicyLimits l) => switch (this) {
    order => l.maxOrderNotional,
    position => l.maxPositionNotional,
    exposure => l.maxGrossExposure,
    dailyLoss => l.maxDailyLoss,
    _ => null,
  };

  /// The value exactly as the server sent it, or null when the platform default applies.
  String? wire(api.RiskPolicy p) => switch (this) {
    drawdown => p.limits.maxDrawdownPct,
    leverage => p.limits.maxLeverage,
    concentration => p.limits.maxConcentrationPct,
    priceCollar => p.limits.priceCollarPct,
    ordersPerMinute => p.limits.maxOrdersPerMinute?.toString(),
    quoteAge => p.limits.maxQuoteAgeMs?.toString(),
    volatility => p.pauses?.maxVolatilityRatio,
    losingStreak => p.pauses?.maxLosingStreak?.toString(),
    venueShare => p.budgets?.maxVenueExposurePct,
    classShare => p.budgets?.maxAssetClassExposurePct,
    currencyShare => p.budgets?.maxCurrencyExposurePct,
    strategyShare => p.budgets?.maxStrategyExposurePct,
    togetherShare => p.budgets?.maxCorrelatedExposurePct,
    _ => _money(p.limits)?.amount,
  };

  String shown(api.RiskPolicy p) {
    final money = _money(p.limits);
    if (money != null) return Strings.money(money);
    final value = wire(p);
    return value == null ? Strings.platformDefault : Strings.amount(value);
  }

  /// The value among [limits], or null when it is not set there.
  String? among(api.RiskLimits limits) => switch (this) {
    order => Strings.money(limits.maxOrderNotional),
    position => Strings.money(limits.maxPositionNotional),
    exposure => Strings.money(limits.maxGrossExposure),
    dailyLoss => Strings.money(limits.maxDailyLoss),
    drawdown => limits.maxDrawdownPct,
    leverage => limits.maxLeverage,
    concentration => limits.maxConcentrationPct,
    priceCollar => limits.priceCollarPct,
    ordersPerMinute => limits.maxOrdersPerMinute?.toString(),
    quoteAge => limits.maxQuoteAgeMs?.toString(),
    volatility => limits.maxVolatilityRatio,
    losingStreak => limits.maxLosingStreak?.toString(),
    venueShare => limits.budgets?.maxVenueExposurePct,
    classShare => limits.budgets?.maxAssetClassExposurePct,
    currencyShare => limits.budgets?.maxCurrencyExposurePct,
    strategyShare => limits.budgets?.maxStrategyExposurePct,
    togetherShare => limits.budgets?.maxCorrelatedExposurePct,
  };

  static String clean(String typed) => typed.trim().replaceAll(',', '');

  /// Why the text cannot be sent, or null. An empty field is judged by [complete].
  String? problemWith(String typed) {
    final text = clean(typed);
    if (text.isEmpty) return null;
    if (kind == LimitKind.share && !_isShare(text)) return Strings.shareNumber;
    if (kind == LimitKind.count) return RegExp(r'^[1-9]\d{0,8}$').hasMatch(text) ? null : Strings.wholeNumber;
    final positive =
        RegExp(r'^(0|[1-9][0-9]*)(\.[0-9]+)?$').hasMatch(text) && !(Decimal.tryParse(text)?.isZero ?? true);
    return positive ? null : Strings.positiveNumber;
  }

  /// Above zero and at most 100, compared as text so that nothing is rounded.
  static bool _isShare(String text) =>
      RegExp(r'^(100(\.0+)?|[1-9]?[0-9](\.[0-9]+)?)$').hasMatch(text) && !RegExp(r'^[0.]+$').hasMatch(text);

  static bool complete(Map<LimitField, String> typed) => values.every((field) {
    final text = typed[field] ?? '';
    return field.problemWith(text) == null && (field.optional || clean(text).isNotEmpty);
  });

  /// Amounts and ratios are sent as the exact text typed. They are never made into a number.
  ///
  /// The shares are always sent whole: leaving them out would keep the ones already set. [budgets]
  /// are the ones being replaced; those for a named market place or strategy are kept.
  static api.RiskLimits toWire(Map<LimitField, String> typed, String currency, {api.RiskBudgets? budgets}) {
    String text(LimitField f) => clean(typed[f] ?? '');
    String? maybe(LimitField f) => text(f).isEmpty ? null : text(f);
    api.Money money(LimitField f) => api.Money(amount: text(f), currency: currency);
    final anyShare = values.any((f) => f.kind == LimitKind.share && text(f).isNotEmpty);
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
      budgets: budgets == null && !anyShare
          ? null
          : api.RiskBudgets(
              maxVenueExposurePct: maybe(venueShare),
              maxAssetClassExposurePct: maybe(classShare),
              maxCurrencyExposurePct: maybe(currencyShare),
              maxStrategyExposurePct: maybe(strategyShare),
              maxCorrelatedExposurePct: maybe(togetherShare),
              venueBudgets: budgets?.venueBudgets ?? const [],
              strategyBudgets: budgets?.strategyBudgets ?? const [],
            ),
    );
  }
}
