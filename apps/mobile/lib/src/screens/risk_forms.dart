import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../risk/limit_fields.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'emergency_stop.dart';

/// Changes an account's limits. Closes with true once the server has stored them.
class LimitsScreen extends StatefulWidget {
  const LimitsScreen({super.key, required this.session, required this.account, required this.policy});

  final SessionController session;
  final api.Account account;

  /// The policy being replaced. Its version is fixed while the form is open: if someone else
  /// changes the limits meanwhile, the server refuses this change instead of losing theirs.
  final api.RiskPolicy? policy;

  @override
  State<LimitsScreen> createState() => _LimitsScreenState();
}

class _LimitsScreenState extends State<LimitsScreen> {
  late final _submission = Submission(widget.session);
  late final _controllers = {
    for (final field in LimitField.values)
      field: TextEditingController(text: widget.policy == null ? '' : field.wire(widget.policy!) ?? ''),
  };
  late final _currency = widget.policy?.limits.maxOrderNotional.currency ?? widget.account.baseCurrency;

  bool get _namedShares {
    final budgets = widget.policy?.budgets;
    return budgets != null && (budgets.venueBudgets.isNotEmpty || budgets.strategyBudgets.isNotEmpty);
  }

  Map<LimitField, String> get _typed => {for (final e in _controllers.entries) e.key: e.value.text};

  @override
  void dispose() {
    _submission.dispose();
    for (final controller in _controllers.values) {
      controller.dispose();
    }
    super.dispose();
  }

  Future<void> _save() async {
    final limits = LimitField.toWire(_typed, _currency, budgets: widget.policy?.budgets);
    final saved = await _submission.send(
      limits,
      (key) => widget.session.backend.updateRiskPolicy(
        widget.account.accountId,
        limits,
        version: widget.policy?.version ?? 0,
        key: key,
      ),
    );
    if (mounted && saved != null) Navigator.of(context).pop(true);
  }

  Widget _field(LimitField field) => Padding(
    padding: const EdgeInsets.only(bottom: 16),
    child: TextField(
      controller: _controllers[field],
      enabled: !_submission.busy,
      keyboardType: TextInputType.numberWithOptions(decimal: field.kind != LimitKind.count),
      decoration: InputDecoration(
        labelText: field.kind == LimitKind.amount ? '${field.label} ($_currency)' : field.label,
        errorText: field.problemWith(_controllers[field]!.text),
        border: const OutlineInputBorder(),
      ),
    ),
  );

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(Strings.limitsFor(widget.account.name)),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, ..._controllers.values]),
        builder: (context, _) => SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(Strings.limitsIntro),
              const SizedBox(height: 16),
              for (final field in LimitField.values.where((f) => !f.optional)) _field(field),
              const Padding(padding: EdgeInsets.only(bottom: 16), child: Text(Strings.optionalLimits)),
              for (final field in LimitField.values.where((f) => f.optional && f.kind != LimitKind.share))
                _field(field),
              Text(Strings.sharesOfLimit, style: Theme.of(context).textTheme.titleMedium),
              const Padding(padding: EdgeInsets.only(bottom: 16), child: Text(Strings.sharesIntro)),
              for (final field in LimitField.values.where((f) => f.kind == LimitKind.share)) _field(field),
              if (_namedShares)
                const Padding(padding: EdgeInsets.only(bottom: 16), child: Text(Strings.namedSharesKept)),
              if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
              FilledButton(
                onPressed: _submission.busy || !LimitField.complete(_typed) ? null : _save,
                child: const Text(Strings.saveLimits),
              ),
              if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
              TextButton(
                onPressed: _submission.busy ? null : () => Navigator.of(context).pop(),
                child: const Text(Strings.cancel),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}

/// Shows a mandate's exact bounds before it is approved or withdrawn. Closes with true once
/// the server has recorded the decision.
class MandateScreen extends StatefulWidget {
  const MandateScreen({super.key, required this.session, required this.mandate, required this.approve});

  final SessionController session;
  final api.Mandate mandate;
  final bool approve;

  @override
  State<MandateScreen> createState() => _MandateScreenState();
}

class _MandateScreenState extends State<MandateScreen> {
  late final _submission = Submission(widget.session);
  late final _symbols = Loader(widget.session, () async {
    final instruments = await Future.wait(widget.mandate.terms.instrumentIds.map(widget.session.backend.instrument));
    return {for (final i in instruments) i.instrumentId: i.symbol};
  });

  @override
  void initState() {
    super.initState();
    _symbols.load();
  }

  @override
  void dispose() {
    _submission.dispose();
    _symbols.dispose();
    super.dispose();
  }

  Future<void> _decide() async {
    final backend = widget.session.backend;
    final id = widget.mandate.mandateId;
    final decided = await _submission.send(
      id,
      (key) => widget.approve ? backend.approveMandate(id, key: key) : backend.revokeMandate(id, key: key),
    );
    if (mounted && decided != null) Navigator.of(context).pop(true);
  }

  @override
  Widget build(BuildContext context) {
    final terms = widget.mandate.terms;
    final approve = widget.approve;
    final label = approve ? Strings.approveMandate : Strings.withdrawMandate;
    return Scaffold(
      appBar: AppBar(
        title: Text(label),
        actions: [EmergencyStopAction(session: widget.session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: ListenableBuilder(
          listenable: Listenable.merge([_submission, _symbols]),
          builder: (context, _) {
            final symbols = _symbols.value?.$1 ?? const <String, String>{};
            return SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(approve ? Strings.approveIntro : Strings.withdrawIntro),
                  const SizedBox(height: 16),
                  ValueRow(Strings.capital, Strings.money(terms.maxCapital)),
                  ValueRow(Strings.largestLoss, Strings.money(terms.maxLoss)),
                  if (terms.maxLeverage != null) ValueRow(Strings.largestLeverage, Strings.amount(terms.maxLeverage)),
                  // An instrument whose name cannot be read is shown by its ID, never left out.
                  ValueRow(Strings.instruments, terms.instrumentIds.map((id) => symbols[id] ?? id).join('\n')),
                  ValueRow(Strings.strategies, terms.strategyVersionIds.join('\n')),
                  if (terms.timeWindows.isNotEmpty) ValueRow(Strings.onlyDuring, terms.timeWindows.join('\n')),
                  ValueRow(Strings.until, Strings.moment(terms.expiresAt)),
                  if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                  const SizedBox(height: 16),
                  FilledButton(
                    style: approve ? null : dangerButton(context),
                    onPressed: _submission.busy ? null : _decide,
                    child: Text(label),
                  ),
                  if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
                  TextButton(
                    onPressed: _submission.busy ? null : () => Navigator.of(context).pop(),
                    child: Text(approve ? Strings.notNow : Strings.keepIt),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }
}
