import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;

import '../orders/order_flow.dart';
import '../strings.dart';

/// A strategy's rules as the research service holds them. The app fills in the values the
/// server lists as editable and understands nothing else in them.
typedef Spec = Map<String, Object>;

/// The value at a dotted path such as `params.fast_period`, or null.
Object? readPath(Spec spec, String path) {
  Object? at = spec;
  for (final name in path.split('.')) {
    if (at is! Map) return null;
    at = at[name];
  }
  return at;
}

bool hasPath(Spec spec, String path) {
  final names = path.split('.');
  final parent = names.length == 1 ? spec : readPath(spec, names.sublist(0, names.length - 1).join('.'));
  return parent is Map && parent.containsKey(names.last);
}

/// A copy with the value at [path] replaced, or removed when [value] is null.
Spec writePath(Spec spec, String path, Object? value) =>
    _write(spec, path.split('.'), value).map((name, held) => MapEntry(name, held as Object));

Map<String, Object?> _write(Map<String, Object?> at, List<String> names, Object? value) {
  final copy = {...at};
  final name = names.first;
  if (names.length > 1) {
    final inner = copy[name];
    copy[name] = _write(inner is Map ? inner.cast<String, Object?>() : const {}, names.sublist(1), value);
  } else if (value == null) {
    copy.remove(name);
  } else {
    copy[name] = value;
  }
  return copy;
}

const weightsPath = 'params.weights';

/// The target weights of a rebalancing strategy, or null for every other kind.
Map<String, String>? readWeights(Spec spec) => switch (readPath(spec, weightsPath)) {
  final Map<Object?, Object?> weights => {for (final MapEntry(:key, :value) in weights.entries) '$key': '$value'},
  _ => null,
};

/// The values a walk-forward test tries, by the path of the value it tunes.
Map<String, String> readTunable(Spec spec) => {
  if (spec['tunable'] case final Map<Object?, Object?> tunable)
    for (final MapEntry(:key, :value) in tunable.entries)
      if (value is List) '$key': value.join(', '),
};

/// One editable value of a template: its text in the form, what is wrong with it, and how the
/// rules want it.
extension ParameterField on api.StrategyParameter {
  bool get isChoice => valueType == api.StrategyParameterValueTypeEnum.CHOICE;
  bool get isInteger => valueType == api.StrategyParameterValueTypeEnum.INTEGER;

  String get fieldLabel => valueType == api.StrategyParameterValueTypeEnum.PERCENT ? '$label (%)' : label;

  String textIn(Spec spec) => switch (readPath(spec, path)) {
    final String text => text,
    final int number => '$number',
    _ => '',
  };

  /// A value the starting rules carry may not be left out, except a protection such as a stop.
  bool requiredIn(Spec spec) => textIn(spec).isNotEmpty && !path.startsWith('risk.');

  String? problemWith(String typed, {required bool required}) {
    if (isChoice) return null;
    final text = TypedNumber.clean(typed);
    if (text.isEmpty) return required ? Strings.enterValue : null;
    if (isInteger ? !RegExp(r'^[1-9]\d{0,8}$').hasMatch(text) : !TypedNumber.isPositive(text)) {
      return isInteger ? Strings.wholeNumber : Strings.aboveZero;
    }
    final value = Decimal.parse(text);
    final low = minimum == null ? null : Decimal.tryParse(minimum!);
    final high = maximum == null ? null : Decimal.tryParse(maximum!);
    if (low != null && value < low) return Strings.atLeast(minimum!);
    if (high != null && value > high) return Strings.atMost(maximum!);
    return null;
  }

  /// Counts are integers; every other figure is exact decimal text.
  Object? valueOf(String typed) {
    if (isChoice) return typed;
    final text = TypedNumber.clean(typed);
    if (text.isEmpty) return null;
    return isInteger ? int.parse(text) : text;
  }
}
