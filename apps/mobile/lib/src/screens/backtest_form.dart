import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/day_row.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'order_ticket.dart';

/// Starts a test of one saved version on past prices. Closes with the test.
class BacktestFormScreen extends StatefulWidget {
  const BacktestFormScreen({super.key, required this.session, required this.version, required this.heldOut});

  final SessionController session;
  final api.StrategyVersion version;

  /// The newest prices of this strategy are already held back, which cannot be undone.
  final bool heldOut;

  @override
  State<BacktestFormScreen> createState() => _BacktestFormScreenState();
}

class _BacktestFormScreenState extends State<BacktestFormScreen> {
  /// The money the strategy is written for, when it says so.
  late final _money = TextEditingController(
    text: switch (readPath(widget.version.spec, 'goal.capital.amount')) {
      final String amount => amount,
      _ => '100000',
    },
  );
  final _steps = TextEditingController(text: '4');
  late final _submission = Submission(widget.session);

  /// A rebalancing strategy names its instruments in its rules; any other is tested on one.
  late final List<String>? _own = readWeights(widget.version.spec)?.keys.toList();
  late List<String> _instruments = _own ?? const [];
  late DateTime _to = DayRow.today();
  late DateTime _from = DateTime.utc(_to.year, _to.month, _to.day - 730);
  DateTime? _holdout;
  api.BacktestRequestModeEnum _mode = api.BacktestRequestModeEnum.WALK_FORWARD;
  String? _model;

  late final _facts = Loader(widget.session, () async {
    final backend = widget.session.backend;
    final models = await backend.costModels();
    return (id: _instruments.first, instrument: await backend.knownInstrument(_instruments.first), models: models);
  });

  @override
  void initState() {
    super.initState();
    if (_instruments.isNotEmpty) _facts.load();
  }

  @override
  void dispose() {
    _money.dispose();
    _steps.dispose();
    _submission.dispose();
    _facts.dispose();
    super.dispose();
  }

  void _pick(String id) {
    setState(() {
      _instruments = [id];
      _model = null;
    });
    _facts.load();
  }

  bool get _walks => _mode == api.BacktestRequestModeEnum.WALK_FORWARD;
  bool get _daysOk => _from.isBefore(_to);
  bool get _holdoutOk => _holdout == null || (_holdout!.isAfter(_from) && _holdout!.isBefore(_to));

  int? get _folds {
    final steps = RegExp(r'^\d{1,2}$').hasMatch(_steps.text.trim()) ? int.parse(_steps.text.trim()) : 0;
    return steps >= 2 && steps <= 50 ? steps : null;
  }

  Future<void> _start(String currency, api.CostModel model) async {
    final money = TypedNumber.clean(_money.text);
    final folds = _walks ? _folds : null;
    final request = api.BacktestRequest(
      strategyVersionId: widget.version.strategyVersionId,
      instrumentIds: _instruments,
      from: _from,
      to: _to,
      initialCapital: api.Money(amount: money, currency: currency),
      costModelVersion: model.version,
      mode: _mode,
      walkForwardFolds: folds,
      holdoutFrom: _holdout,
    );
    final started = await _submission.send((
      _instruments.join(' '),
      _from,
      _to,
      money,
      model.version,
      folds,
      _holdout,
    ), (key) => widget.session.backend.createBacktest(request, key: key));
    if (mounted && started != null) Navigator.of(context).pop(started);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.testOnPast),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_submission, _facts, _money, _steps]),
          builder: (context, _) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: _form(context)),
        ),
      ),
    ),
  );

  List<Widget> _form(BuildContext context) {
    final theme = Theme.of(context);
    final busy = _submission.busy;
    // An answer about the instrument chosen before this one does not count.
    final facts = switch (_facts.value?.$1) {
      final known? when known.id == _instruments.firstOrNull => known,
      _ => null,
    };
    final currency = facts?.instrument.quoteCurrency;
    final fitting = [
      for (final model in facts?.models ?? const <api.CostModel>[])
        if (model.currency == currency && model.assetClasses.contains(facts!.instrument.assetClass)) model,
    ];
    final model = fitting.where((m) => m.version == _model).firstOrNull ?? fitting.firstOrNull;
    final moneyOk = TypedNumber.isPositive(TypedNumber.clean(_money.text));
    final ready = moneyOk && _daysOk && _holdoutOk && (!_walks || _folds != null);
    const gap = SizedBox(height: 16);
    InputDecoration field(String label, {String? help, String? error}) => InputDecoration(
      labelText: label,
      helperText: help,
      helperMaxLines: 4,
      errorText: error,
      border: const OutlineInputBorder(),
    );
    return [
      Text(Strings.version(widget.version.version), style: theme.textTheme.titleLarge),
      gap,
      if (_instruments.isEmpty)
        InstrumentSearch(session: widget.session, onPick: _pick)
      else ...[
        const Text(Strings.instruments, style: TextStyle(fontWeight: FontWeight.w600)),
        for (final id in _instruments)
          InstrumentBuilder(
            backend: widget.session.backend,
            id: id,
            builder: (context, instrument) => Text(instrument?.symbol ?? id),
          ),
        if (_own == null)
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: TextButton(
              onPressed: busy ? null : () => setState(() => _instruments = const []),
              child: const Text(Strings.change),
            ),
          ),
        if (_facts.loading) const LinearProgressIndicator(minHeight: 2),
        if (_facts.failure != null) FailureView(failure: _facts.failure!, onRetry: _facts.load, compact: true),
      ],
      gap,
      DayRow(Strings.firstDay, _from, busy ? null : (day) => setState(() => _from = day ?? _from)),
      DayRow(Strings.lastDay, _to, busy ? null : (day) => setState(() => _to = day ?? _to)),
      if (!_daysOk) Text(Strings.testDaysWrong, style: TextStyle(color: theme.colorScheme.error)),
      gap,
      TextField(
        controller: _money,
        enabled: !busy,
        keyboardType: const TextInputType.numberWithOptions(decimal: true),
        decoration: field(Strings.startingMoneyIn(currency), error: moneyOk ? null : Strings.aboveZero),
      ),
      gap,
      DropdownButtonFormField<api.BacktestRequestModeEnum>(
        initialValue: _mode,
        isExpanded: true,
        decoration: field(Strings.testKindLabel, help: _walks ? Strings.walkForwardHint : Strings.singleRunHint),
        items: const [
          DropdownMenuItem(value: api.BacktestRequestModeEnum.WALK_FORWARD, child: Text(Strings.walkForward)),
          DropdownMenuItem(value: api.BacktestRequestModeEnum.SINGLE, child: Text(Strings.singleRun)),
        ],
        onChanged: busy ? null : (mode) => setState(() => _mode = mode ?? _mode),
      ),
      if (_walks) ...[
        gap,
        TextField(
          controller: _steps,
          enabled: !busy,
          keyboardType: TextInputType.number,
          decoration: field(Strings.steps, error: _folds == null ? Strings.stepsWrong : null),
        ),
      ],
      if (facts != null && model == null) const WarningNote(Strings.noCostModel),
      if (model != null) ...[
        gap,
        DropdownButtonFormField<String>(
          key: ValueKey(_instruments.first),
          initialValue: model.version,
          isExpanded: true,
          decoration: field(Strings.costsToAssume),
          items: [for (final m in fitting) DropdownMenuItem(value: m.version, child: Text(m.title))],
          onChanged: busy ? null : (version) => setState(() => _model = version),
        ),
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          expandedCrossAxisAlignment: CrossAxisAlignment.start,
          title: const Text(Strings.whatThisAssumes),
          children: [
            for (final line in [...model.assumptions, ?model.sourceNote]) Text(line),
          ],
        ),
      ],
      if (!widget.heldOut) ...[
        gap,
        DayRow(Strings.holdBack, _holdout, busy ? null : (day) => setState(() => _holdout = day), clearable: true),
        if (!_holdoutOk) Text(Strings.holdBackWrong, style: TextStyle(color: theme.colorScheme.error)),
        Text(Strings.holdBackHint, style: theme.textTheme.bodySmall),
      ],
      if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
      gap,
      FilledButton(
        onPressed: busy || !ready || model == null || currency == null ? null : () => _start(currency, model),
        child: const Text(Strings.runTest),
      ),
      if (busy) const LinearProgressIndicator(minHeight: 2),
    ];
  }
}
