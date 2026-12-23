import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/day_row.dart';
import '../widgets/failure_view.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'order_ticket.dart';

/// Proposes a permission for a bot: which rules, on which instruments, how much and until
/// when. It allows nothing until it is approved. Closes with the proposed mandate.
class MandateFormScreen extends StatefulWidget {
  const MandateFormScreen({super.key, required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<MandateFormScreen> createState() => _MandateFormScreenState();
}

class _MandateFormScreenState extends State<MandateFormScreen> {
  /// The risk service accepts at most 366 days.
  static const _longest = Duration(days: 365);

  final _capital = TextEditingController();
  final _loss = TextEditingController();
  late final _submission = Submission(widget.session);
  late final _strategies = Loader(widget.session, () async {
    final page = await widget.session.backend.strategies(limit: 200);
    return [
      for (final strategy in page.items)
        if (strategy.versions.isNotEmpty &&
            strategy.status != api.StrategyStatus.SUSPENDED &&
            strategy.status != api.StrategyStatus.RETIRED)
          strategy,
    ];
  });

  api.Strategy? _strategy;
  String? _picked;
  DateTime _until = DayRow.today().add(const Duration(days: 30));

  @override
  void initState() {
    super.initState();
    _strategies.load();
  }

  @override
  void dispose() {
    _capital.dispose();
    _loss.dispose();
    _submission.dispose();
    _strategies.dispose();
    super.dispose();
  }

  api.StrategyVersion? get _version => _strategy?.versions.last;

  /// A rebalancing strategy names its instruments in its rules; any other is given one.
  List<String>? get _own => _version == null ? null : readWeights(_version!.spec)?.keys.toList();
  List<String> get _instruments => _own ?? [?_picked];

  bool get _lossOk {
    final capital = TypedNumber.clean(_capital.text);
    final loss = TypedNumber.clean(_loss.text);
    return TypedNumber.isPositive(loss) &&
        TypedNumber.isPositive(capital) &&
        Decimal.parse(loss).compareTo(Decimal.parse(capital)) <= 0;
  }

  Future<void> _propose() async {
    final version = _version!.strategyVersionId;
    final instruments = _instruments;
    final capital = TypedNumber.clean(_capital.text);
    final loss = TypedNumber.clean(_loss.text);
    final currency = widget.account.baseCurrency;
    final terms = api.MandateCreate(
      accountId: widget.account.accountId,
      strategyVersionIds: [version],
      instrumentIds: instruments,
      mode: api.ExecutionMode.PAPER,
      maxCapital: api.Money(amount: capital, currency: currency),
      maxLoss: api.Money(amount: loss, currency: currency),
      // The chosen day still counts.
      expiresAt: _until.add(const Duration(days: 1)).subtract(const Duration(seconds: 1)),
    );
    final proposed = await _submission.send((
      version,
      instruments.join(' '),
      capital,
      loss,
      _until,
    ), (key) => widget.session.backend.proposeMandate(terms, key: key));
    if (mounted && proposed != null) Navigator.of(context).pop(proposed);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.newBotPermission),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_submission, _strategies, _capital, _loss]),
          builder: (context, _) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: _form(context)),
        ),
      ),
    ),
  );

  List<Widget> _form(BuildContext context) {
    final busy = _submission.busy;
    final strategies = _strategies.value?.$1;
    final currency = widget.account.baseCurrency;
    final capitalOk = TypedNumber.isPositive(TypedNumber.clean(_capital.text));
    const gap = SizedBox(height: 16);
    TextField amount(TextEditingController controller, String label, String? error) => TextField(
      controller: controller,
      enabled: !busy,
      keyboardType: const TextInputType.numberWithOptions(decimal: true),
      decoration: InputDecoration(
        labelText: '$label ($currency)',
        errorText: controller.text.isEmpty ? null : error,
        errorMaxLines: 3,
        border: const OutlineInputBorder(),
      ),
    );
    return [
      Text(widget.account.name, style: Theme.of(context).textTheme.titleLarge),
      const Text(Strings.botPermissionIntro),
      gap,
      if (_strategies.failure != null)
        FailureView(failure: _strategies.failure!, onRetry: _strategies.load, compact: true),
      if (strategies == null) ...[
        if (_strategies.loading) const LinearProgressIndicator(minHeight: 2),
      ] else if (strategies.isEmpty)
        const Text(Strings.noVersionForBot)
      else ...[
        DropdownButtonFormField<String>(
          initialValue: _strategy?.strategyId,
          isExpanded: true,
          decoration: const InputDecoration(labelText: Strings.strategy, border: OutlineInputBorder()),
          items: [
            for (final s in strategies)
              DropdownMenuItem(
                value: s.strategyId,
                child: Text('${s.name} · ${Strings.version(s.versions.last.version)}', overflow: TextOverflow.ellipsis),
              ),
          ],
          onChanged: busy ? null : (id) => setState(() => _strategy = strategies.firstWhere((s) => s.strategyId == id)),
        ),
        if (_strategy case final chosen?) ...[
          if (chosen.summary != null) ...[const SizedBox(height: 8), Text(Strings.readableSummary(chosen.summary!))],
          gap,
          if (_instruments.isEmpty)
            InstrumentSearch(session: widget.session, onPick: (id) => setState(() => _picked = id))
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
                  onPressed: busy ? null : () => setState(() => _picked = null),
                  child: const Text(Strings.change),
                ),
              ),
          ],
          gap,
          amount(_capital, Strings.capital, capitalOk ? null : Strings.aboveZero),
          gap,
          amount(_loss, Strings.largestLoss, _lossOk ? null : Strings.lossWithinCapital),
          gap,
          DayRow(
            Strings.until,
            _until,
            busy ? null : (day) => setState(() => _until = day ?? _until),
            firstDay: DayRow.today(),
            lastDay: DayRow.today().add(_longest),
          ),
        ],
      ],
      if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
      gap,
      FilledButton(
        onPressed: busy || _strategy == null || _instruments.isEmpty || !capitalOk || !_lossOk ? null : _propose,
        child: const Text(Strings.proposePermission),
      ),
      if (busy) const LinearProgressIndicator(minHeight: 2),
    ];
  }
}
