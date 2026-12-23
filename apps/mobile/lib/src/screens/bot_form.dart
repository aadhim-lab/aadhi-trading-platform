import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'mandate_form.dart';
import 'risk_forms.dart';

/// One set of rules that an approved permission allows on this account.
typedef _Permitted = ({api.Mandate mandate, api.StrategyVersionDetail strategy, bool alwaysOpen});

/// Makes a bot from an approved permission: the rules and the instruments come from there, so
/// a bot is never made for something it may not do. Closes with the bot, which is stopped.
class BotFormScreen extends StatefulWidget {
  const BotFormScreen({super.key, required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<BotFormScreen> createState() => _BotFormScreenState();
}

class _BotFormScreenState extends State<BotFormScreen> {
  final _name = TextEditingController();
  final _capital = TextEditingController();
  late final _submission = Submission(widget.session);
  late final _permitted = Loader(widget.session, _read);
  _Permitted? _chosen;
  api.BotScheduleKindEnum _schedule = api.BotScheduleKindEnum.MARKET_HOURS;

  @override
  void initState() {
    super.initState();
    _permitted.load();
  }

  @override
  void dispose() {
    _name.dispose();
    _capital.dispose();
    _submission.dispose();
    _permitted.dispose();
    super.dispose();
  }

  Future<List<_Permitted>> _read() async {
    final backend = widget.session.backend;
    final mandates = await widget.session.forAccount(() => backend.mandates(widget.account.accountId));
    final now = DateTime.now();
    final permitted = <_Permitted>[];
    for (final mandate in mandates) {
      if (mandate.status != api.MandateStatusEnum.APPROVED || !mandate.terms.expiresAt.isAfter(now)) continue;
      for (final version in mandate.terms.strategyVersionIds) {
        final strategy = await backend.strategyVersion(version);
        if (strategy.status == api.StrategyStatus.SUSPENDED || strategy.status == api.StrategyStatus.RETIRED) continue;
        permitted.add((
          mandate: mandate,
          strategy: strategy,
          alwaysOpen: await _alwaysOpen(mandate.terms.instrumentIds),
        ));
      }
    }
    return permitted;
  }

  Future<bool> _alwaysOpen(List<String> instruments) async {
    for (final id in instruments) {
      if ((await widget.session.backend.knownInstrument(id)).calendar != '24x7') return false;
    }
    return true;
  }

  void _choose(_Permitted chosen) => setState(() {
    _chosen = chosen;
    _capital.text = chosen.mandate.terms.maxCapital.amount;
    _schedule = chosen.alwaysOpen ? api.BotScheduleKindEnum.CONTINUOUS : api.BotScheduleKindEnum.MARKET_HOURS;
  });

  /// A person who may approve it themselves goes straight on to review it.
  Future<void> _ask() async {
    final navigator = Navigator.of(context);
    final proposed = await navigator.push(
      MaterialPageRoute<api.Mandate>(
        builder: (_) => MandateFormScreen(session: widget.session, account: widget.account),
      ),
    );
    if (mounted && proposed != null && (widget.session.me?.canApprove(proposed) ?? false)) {
      await navigator.push(
        MaterialPageRoute<bool>(
          builder: (_) => MandateScreen(session: widget.session, mandate: proposed, approve: true),
        ),
      );
    }
    if (!mounted) return;
    setState(() => _chosen = null);
    await _permitted.load();
  }

  bool get _capitalOk {
    final typed = TypedNumber.clean(_capital.text);
    return TypedNumber.isPositive(typed) &&
        _chosen != null &&
        Decimal.parse(typed).compareTo(Decimal.parse(_chosen!.mandate.terms.maxCapital.amount)) <= 0;
  }

  Future<void> _create() async {
    final chosen = _chosen!;
    final terms = chosen.mandate.terms;
    final name = _name.text.trim();
    final capital = TypedNumber.clean(_capital.text);
    final bot = api.BotCreate(
      name: name,
      accountId: widget.account.accountId,
      strategyVersionId: chosen.strategy.version.strategyVersionId,
      mandateId: chosen.mandate.mandateId,
      instrumentIds: terms.instrumentIds,
      schedule: api.BotSchedule(kind: _schedule),
      parameters: {
        'capital': {'amount': capital, 'currency': terms.maxCapital.currency},
      },
    );
    final created = await _submission.send((
      bot.mandateId,
      bot.strategyVersionId,
      name,
      capital,
      _schedule,
    ), (key) => widget.session.backend.createBot(bot, key: key));
    if (mounted && created != null) Navigator.of(context).pop(created);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.newBot),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_submission, _permitted, _name, _capital]),
          builder: (context, _) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: _form(context)),
        ),
      ),
    ),
  );

  List<Widget> _form(BuildContext context) {
    final busy = _submission.busy;
    final permitted = _permitted.value?.$1;
    final chosen = _chosen;
    const gap = SizedBox(height: 16);
    return [
      Text(widget.account.name, style: Theme.of(context).textTheme.titleLarge),
      const Text(Strings.newBotIntro),
      gap,
      if (_permitted.failure != null)
        FailureView(failure: _permitted.failure!, onRetry: _permitted.load, compact: true),
      if (permitted == null) ...[
        if (_permitted.loading) const LinearProgressIndicator(minHeight: 2),
      ] else ...[
        if (permitted.isEmpty) ...[
          const Text(Strings.noPermissionYet, style: TextStyle(fontWeight: FontWeight.w600)),
          const Text(Strings.noPermissionYetDetail),
        ] else
          DropdownButtonFormField<_Permitted>(
            key: ValueKey(permitted.length),
            initialValue: chosen,
            isExpanded: true,
            decoration: const InputDecoration(labelText: Strings.botPermission, border: OutlineInputBorder()),
            items: [
              for (final p in permitted)
                DropdownMenuItem(
                  value: p,
                  child: Text(
                    '${p.strategy.name} · ${Strings.version(p.strategy.version.version)}',
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
            ],
            onChanged: busy ? null : (p) => _choose(p!),
          ),
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(onPressed: busy ? null : _ask, child: const Text(Strings.newBotPermission)),
        ),
      ],
      if (chosen != null) ...[
        for (final id in chosen.mandate.terms.instrumentIds)
          InstrumentBuilder(
            backend: widget.session.backend,
            id: id,
            builder: (context, instrument) => ValueRow(Strings.instrument, instrument?.symbol ?? id),
          ),
        ValueRow(Strings.capitalAtMost, Strings.money(chosen.mandate.terms.maxCapital)),
        ValueRow(Strings.largestLoss, Strings.money(chosen.mandate.terms.maxLoss)),
        ValueRow(Strings.until, Strings.moment(chosen.mandate.terms.expiresAt)),
        gap,
        TextField(
          controller: _name,
          enabled: !busy,
          maxLength: 80,
          decoration: const InputDecoration(labelText: Strings.name, border: OutlineInputBorder()),
        ),
        gap,
        TextField(
          controller: _capital,
          enabled: !busy,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(
            labelText: '${Strings.capital} (${chosen.mandate.terms.maxCapital.currency})',
            helperText: Strings.botCapitalHint,
            helperMaxLines: 3,
            errorText: _capitalOk ? null : Strings.capitalWithinPermission,
            errorMaxLines: 3,
            border: const OutlineInputBorder(),
          ),
        ),
        gap,
        DropdownButtonFormField<api.BotScheduleKindEnum>(
          key: ValueKey(chosen),
          initialValue: _schedule,
          isExpanded: true,
          decoration: const InputDecoration(labelText: Strings.whenItLooks, border: OutlineInputBorder()),
          items: const [
            DropdownMenuItem(value: api.BotScheduleKindEnum.MARKET_HOURS, child: Text(Strings.marketHours)),
            DropdownMenuItem(value: api.BotScheduleKindEnum.CONTINUOUS, child: Text(Strings.allTheTime)),
          ],
          onChanged: busy ? null : (kind) => setState(() => _schedule = kind ?? _schedule),
        ),
      ],
      if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
      gap,
      FilledButton(
        onPressed: busy || !_capitalOk || _name.text.trim().isEmpty ? null : _create,
        child: const Text(Strings.makeBot),
      ),
      const Text(Strings.makeBotDetail),
      if (busy) const LinearProgressIndicator(minHeight: 2),
    ];
  }
}
