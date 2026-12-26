import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:flutter/widgets.dart';

import '../orders/order_flow.dart';
import '../strings.dart';
import 'spec.dart';

const goalPath = 'goal';

/// What a strategy is for, as it is typed: its market, objective, money and largest loss.
/// What the server read in a description fills the fields that were left empty.
class GoalForm {
  GoalForm(this.options, {this.objective});

  /// The form of a strategy that has a goal already.
  factory GoalForm.of(api.StrategyTemplateList options, Spec spec) {
    final form = GoalForm(options);
    final goal = api.StrategyGoal.fromJson(readPath(spec, goalPath));
    if (goal != null) form._fill(goal);
    return form;
  }

  final api.StrategyTemplateList options;
  api.StrategyMarket? market;
  api.StrategyObjective? objective;
  String? _currency;
  final capital = TextEditingController();
  final loss = TextEditingController();

  void dispose() {
    capital.dispose();
    loss.dispose();
  }

  /// The service offers no goals: then there is nothing to ask.
  bool get offered => options.markets.isNotEmpty && options.objectives.isNotEmpty;

  List<String> get currencies =>
      options.markets.where((option) => option.market == market).firstOrNull?.currencies ?? const [];
  String? get currency => currencies.contains(_currency) ? _currency : currencies.firstOrNull ?? _currency;
  set currency(String? value) => _currency = value;

  bool get isEmpty => market == null && objective == null && capital.text.trim().isEmpty && loss.text.trim().isEmpty;

  String? get capitalProblem => _problem(capital.text);
  String? get lossProblem {
    final wrong = _problem(loss.text);
    if (wrong != null) return wrong;
    final (most, lost) = (TypedNumber.clean(capital.text), TypedNumber.clean(loss.text));
    if (lost.isEmpty || !TypedNumber.isPositive(most)) return null;
    return Decimal.parse(lost) > Decimal.parse(most) ? Strings.lossAboveMoney : null;
  }

  static String? _problem(String typed) {
    final text = TypedNumber.clean(typed);
    return text.isEmpty || TypedNumber.isPositive(text) ? null : Strings.aboveZero;
  }

  bool get sound => capitalProblem == null && lossProblem == null;
  bool get complete =>
      sound &&
      market != null &&
      objective != null &&
      TypedNumber.clean(capital.text).isNotEmpty &&
      TypedNumber.clean(loss.text).isNotEmpty;

  void _fill(api.StrategyGoal read) {
    market ??= read.market;
    objective ??= read.objective;
    _currency ??= read.capital?.currency ?? read.maxLoss?.currency;
    if (capital.text.trim().isEmpty) capital.text = read.capital?.amount ?? '';
    if (loss.text.trim().isEmpty) loss.text = read.maxLoss?.amount ?? '';
  }

  /// What the text said, for the fields that were empty when it was read.
  api.StrategyGoal? _read;

  /// Puts what the server read in the text into the fields still empty.
  void read(api.StrategyGoal? goal) {
    if (goal == null) return;
    _read = api.StrategyGoal(
      market: market == null ? goal.market : _read?.market,
      objective: objective == null ? goal.objective : _read?.objective,
      capital: capital.text.trim().isEmpty ? goal.capital : _read?.capital,
      maxLoss: loss.text.trim().isEmpty ? goal.maxLoss : _read?.maxLoss,
    );
    _fill(goal);
  }

  /// The text changed: what was read in the old one goes, unless the person has changed it.
  void forget() {
    final read = _read;
    if (read == null) return;
    _read = null;
    if (market == read.market) market = null;
    if (objective == read.objective) objective = null;
    if (capital.text == read.capital?.amount) capital.clear();
    if (loss.text == read.maxLoss?.amount) loss.clear();
    if (capital.text.isEmpty && loss.text.isEmpty) _currency = null;
  }

  api.StrategyGoal get goal =>
      api.StrategyGoal(market: market, objective: objective, capital: _money(capital.text), maxLoss: _money(loss.text));

  api.Money? _money(String typed) {
    final text = TypedNumber.clean(typed);
    final unit = currency;
    return text.isEmpty || unit == null ? null : api.Money(amount: text, currency: unit);
  }
}

/// The objective a kind of strategy usually serves, to start the form with.
api.StrategyObjective? usualObjective(api.StrategyKind kind, api.StrategyTemplateList options) =>
    options.objectives.where((option) => option.kinds.contains(kind)).firstOrNull?.objective;

/// Whether the server holds a whole goal, so that saving cannot lose a part of it.
bool isWholeGoal(api.StrategyGoal? goal) =>
    goal?.market != null && goal?.objective != null && goal?.capital != null && goal?.maxLoss != null;
