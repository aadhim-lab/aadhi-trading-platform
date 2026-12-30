import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../risk/start_limits.dart';
import '../session/session_controller.dart';
import '../strategies/guided_autopilot.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'bots.dart';
import 'careful_limits.dart';
import 'guided_start.dart';
import 'strategies.dart';

/// Before the plan runs by itself: everything the one confirmation covers.
class AutopilotConsent extends StatefulWidget {
  const AutopilotConsent({
    super.key,
    required this.session,
    required this.plan,
    required this.limits,
    required this.onOpenRisk,
    required this.onConfirm,
    required this.running,
    required this.failure,
  });

  final SessionController session;
  final api.GuidedStartPlan plan;
  final Loader<StartLimits> limits;
  final VoidCallback onOpenRisk;
  final void Function({required bool allowPractice}) onConfirm;
  final bool running;
  final ApiFailure? failure;

  @override
  State<AutopilotConsent> createState() => _AutopilotConsentState();
}

class _AutopilotConsentState extends State<AutopilotConsent> {
  late final _candidates = mayBeNamed(widget.plan);

  /// The rules as they are saved. A person agrees to rules they can read.
  late final _rules = Loader(
    widget.session,
    () => Future.wait([for (final c in _candidates) widget.session.backend.strategyVersion(c.strategyVersionId)]),
  );
  bool _practice = false;
  bool _agreed = false;

  @override
  void initState() {
    super.initState();
    _rules.load();
  }

  @override
  void dispose() {
    _rules.dispose();
    super.dispose();
  }

  Future<void> _openStrategy(String strategyId) => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => StrategyScreen(session: widget.session, strategyId: strategyId),
    ),
  );

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([_rules, widget.limits]),
    builder: (context, _) {
      final rules = _rules.value?.$1;
      final limits = widget.limits.value?.$1;
      return PartCard(
        title: Strings.autopilotOffer,
        simulated: true,
        children: rules == null || limits == null
            ? _notReady(rules == null ? _rules : widget.limits)
            : _offer(rules, limits),
      );
    },
  );

  /// Until the rules and the risk limits are known there is nothing to agree to.
  List<Widget> _notReady(Loader<Object?> missing) => [
    if (missing.failure == null)
      const LinearProgressIndicator(minHeight: 2)
    else ...[
      FailureView(failure: missing.failure!, onRetry: missing.load, compact: true),
      const Text(Strings.autopilotNotLoaded),
      if (identical(missing, widget.limits))
        OutlinedButton(onPressed: widget.onOpenRisk, child: const Text(Strings.guidedToRisk)),
    ],
  ];

  /// About the largest order a bot of the plan can ask for, when the account's limit on one
  /// order is below it: risk would refuse such an order. No limit is changed here.
  api.Money? _aboveOrderLimit(api.Money? limit) {
    if (limit == null) return null;
    api.Money? largest;
    for (final candidate in _candidates) {
      final order = candidate.largestOrder;
      if (order == null || order.currency != limit.currency) continue;
      if (largest == null || Decimal.parse(order.amount) > Decimal.parse(largest.amount)) largest = order;
    }
    if (largest == null || Decimal.parse(largest.amount) <= Decimal.parse(limit.amount)) return null;
    return largest;
  }

  List<Widget> _offer(List<api.StrategyVersionDetail> rules, StartLimits account) {
    const gap = SizedBox(height: 16);
    final tooLarge = _aboveOrderLimit(account.largestOrder);
    final limits = widget.plan.limits;
    return [
      Text(Strings.autopilotOnce(limits.permissionDays)),
      const SizedBox(height: 8),
      for (final line in Strings.autopilotDoes) BulletLine(line),
      ExpansionTile(
        tilePadding: EdgeInsets.zero,
        title: Text(Strings.autopilotRules(_candidates.length)),
        children: [for (final (at, candidate) in _candidates.indexed) _rulesOf(candidate, rules[at])],
      ),
      CheckboxListTile(
        contentPadding: EdgeInsets.zero,
        controlAffinity: ListTileControlAffinity.leading,
        value: _practice,
        onChanged: widget.running ? null : (chosen) => setState(() => _practice = chosen ?? false),
        title: const Text(Strings.autopilotPractice),
        subtitle: const Text(Strings.autopilotPracticeHint),
      ),
      gap,
      Text(Strings.autopilotLimits(Strings.money(limits.capital), Strings.money(limits.lossLimit))),
      StartLimitsNote(account, onOpenRisk: widget.onOpenRisk),
      if (tooLarge != null) ...[
        WarningNote(Strings.autopilotOrderLimit(Strings.money(account.largestOrder), Strings.money(tooLarge))),
        OutlinedButton(onPressed: widget.onOpenRisk, child: const Text(Strings.guidedChangeLimits)),
      ],
      CheckboxListTile(
        contentPadding: EdgeInsets.zero,
        controlAffinity: ListTileControlAffinity.leading,
        value: _agreed,
        onChanged: widget.running ? null : (agreed) => setState(() => _agreed = agreed ?? false),
        title: const Text(Strings.autopilotAgree),
        subtitle: const Text(Strings.guidedAgreeHint),
      ),
      if (widget.failure != null) ...[
        FailureView(failure: widget.failure!, compact: true),
        const Text(Strings.guidedKept),
      ],
      gap,
      FilledButton(
        onPressed: widget.running || !_agreed || account.missing
            ? null
            : () => widget.onConfirm(allowPractice: _practice),
        child: const Text(Strings.autopilotTurnOn),
      ),
      if (widget.running) const LinearProgressIndicator(minHeight: 2),
    ];
  }

  Widget _rulesOf(api.GuidedStartCandidate candidate, api.StrategyVersionDetail rules) => Padding(
    padding: const EdgeInsets.only(bottom: 12),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(Strings.guidedOn(candidate.title, candidate.symbol), style: const TextStyle(fontWeight: FontWeight.w600)),
        Text(rules.summary == null ? candidate.description : Strings.readableSummary(rules.summary!)),
        for (final risk in candidate.risks) BulletLine(risk),
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(
            onPressed: () => _openStrategy(candidate.strategyId),
            child: const Text(Strings.autopilotEvidence),
          ),
        ),
      ],
    ),
  );
}

/// The plan running by itself: what it does now, what it changed and why, and the way to turn
/// it off. Everything it says about the present comes from the server.
class AutopilotStatus extends StatefulWidget {
  const AutopilotStatus({
    super.key,
    required this.session,
    required this.account,
    required this.plan,
    required this.pilot,
    required this.onFinish,
    required this.onChanged,
    required this.running,
    required this.failure,
    required this.stale,
  });

  final SessionController session;
  final api.Account account;
  final api.GuidedStartPlan plan;
  final api.GuidedAutopilot pilot;
  final VoidCallback onFinish;
  final ValueChanged<api.GuidedStartPlan> onChanged;
  final bool running;

  /// Why the last setup did not finish.
  final ApiFailure? failure;

  /// Why the plan could not be read again: what is shown may be old.
  final ApiFailure? stale;

  @override
  State<AutopilotStatus> createState() => _AutopilotStatusState();
}

class _AutopilotStatusState extends State<AutopilotStatus> {
  late final _bots = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.allBots(widget.account.accountId)),
  );
  late final _off = Submission(widget.session);
  late final VoidCallback _stopListening;
  bool _asking = false;

  @override
  void initState() {
    super.initState();
    _bots.load();
    _stopListening = widget.session.live.listen(
      {api.StreamTopic.bots},
      accountId: widget.account.accountId,
      _bots.load,
    );
  }

  @override
  void didUpdateWidget(AutopilotStatus old) {
    super.didUpdateWidget(old);
    // With every new answer about the plan, and once a setup has ended.
    if (!identical(old.pilot, widget.pilot) || (old.running && !widget.running)) _bots.load();
  }

  @override
  void dispose() {
    _stopListening();
    _off.dispose();
    _bots.dispose();
    super.dispose();
  }

  Future<void> _turnOff() async {
    final plan = await _off.send(
      #off,
      (key) => widget.session.backend.turnOffAutopilot(widget.plan.guidedStartId, key: key),
    );
    if (mounted && plan != null) widget.onChanged(plan);
  }

  Future<void> _openBot(String botId) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => BotScreen(session: widget.session, botId: botId),
      ),
    );
    if (mounted) await _bots.load();
  }

  String? _title(String? id) {
    final found = widget.plan.candidates.where((c) => c.candidateId == id).firstOrNull;
    return found == null ? null : Strings.guidedOn(found.title, found.symbol);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([_bots, _off]),
    builder: (context, _) {
      final pilot = widget.pilot;
      final on = pilot.status == api.GuidedAutopilotStatusEnum.ON;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PartCard(
            title: Strings.autopilot,
            simulated: true,
            children: _now(context, pilot, on: on),
          ),
          LoaderCard<List<api.Bot>>(
            title: Strings.autopilotBots,
            simulated: true,
            loader: _bots,
            builder: (context, _) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_mine!.isEmpty) const Text(Strings.autopilotNoBots),
                for (final bot in _mine!)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    onTap: () => _openBot(bot.botId),
                    title: Text(bot.name),
                    subtitle: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        ?switch (bot.standByReason ?? bot.stateReason) {
                          final reason? => Text(reason),
                          null => null,
                        },
                        const SizedBox(height: 4),
                        BotStateChip(bot.state),
                      ],
                    ),
                    trailing: const Icon(Icons.chevron_right),
                  ),
              ],
            ),
          ),
          if (pilot.results.isNotEmpty)
            PartCard(
              title: Strings.autopilotLastCheck,
              simulated: true,
              children: [
                SharingNotice(widget.plan.sharingNotice),
                for (final result in pilot.results) _result(context, result),
              ],
            ),
          PartCard(
            title: Strings.autopilotChanges,
            simulated: true,
            children: [
              for (final change in pilot.changes) ...[
                Text(Strings.moment(change.at), style: Theme.of(context).textTheme.bodySmall),
                Text(change.plain),
                const SizedBox(height: 8),
              ],
            ],
          ),
        ],
      );
    },
  );

  /// The bots of this plan, or null before they are known.
  List<api.Bot>? get _mine => _bots.value?.$1.where((bot) => bot.guidedStartId == widget.plan.guidedStartId).toList();

  /// Whether a strategy still lacks its bot, or a bot its first start.
  bool get _unfinished {
    final mine = _mine;
    return mine != null && (mine.length < mayBeNamed(widget.plan).length || mine.any(neverStarted));
  }

  List<Widget> _now(BuildContext context, api.GuidedAutopilot pilot, {required bool on}) {
    const gap = SizedBox(height: 12);
    final colors = SemanticColors.of(context);
    final tried = pilot.lastTriedAt;
    final late = on && tried != null && tried != pilot.lastCheckedAt;
    return [
      Semantics(
        liveRegion: true,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Wrap(
              spacing: 8,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                StatusChip(
                  on ? Strings.autopilotOn : Strings.autopilotOff,
                  color: on ? colors.positive : Theme.of(context).colorScheme.outline,
                ),
                if (pilot.practice) StatusChip(Strings.autopilotPracticeChip, color: colors.warning),
                Text(
                  on ? _title(pilot.selectedCandidateId) ?? Strings.autopilotCash : Strings.autopilotEnded,
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Text(pilot.plain),
          ],
        ),
      ),
      if (widget.stale != null) FailureView(failure: widget.stale!, compact: true),
      if (widget.running || (on && _unfinished)) ...[
        const WarningNote(Strings.autopilotUnfinished),
        if (widget.failure != null) FailureView(failure: widget.failure!, compact: true),
        FilledButton(
          onPressed: widget.running || _bots.loading ? null : widget.onFinish,
          child: const Text(Strings.autopilotFinish),
        ),
        if (widget.running) const LinearProgressIndicator(minHeight: 2),
      ],
      gap,
      ValueRow(
        Strings.autopilotChecked,
        Strings.moment(pilot.lastCheckedAt ?? widget.plan.finishedAt ?? pilot.turnedOnAt),
      ),
      ValueRow(Strings.autopilotChecks, '${pilot.checksMade}'),
      if (on) ValueRow(Strings.autopilotValid, Strings.moment(pilot.validUntil)),
      on
          ? ValueRow(Strings.autopilotEnds, Strings.moment(pilot.endsAt))
          : ValueRow(Strings.autopilotTurnedOff, Strings.moment(pilot.turnedOffAt ?? pilot.endsAt)),
      if (late) WarningNote(Strings.autopilotLate(tried)),
      const SizedBox(height: 8),
      Text(Strings.autopilotLuck, style: Theme.of(context).textTheme.bodySmall),
      if (_off.failure != null) FailureView(failure: _off.failure!, compact: true),
      if (on) ...[gap, ..._wayOut(context)],
    ];
  }

  List<Widget> _wayOut(BuildContext context) => !_asking
      ? [OutlinedButton(onPressed: () => setState(() => _asking = true), child: const Text(Strings.autopilotTurnOff))]
      : [
          const WarningNote(Strings.autopilotOffDetail),
          FilledButton(
            style: dangerButton(context),
            onPressed: _off.busy || widget.running ? null : _turnOff,
            child: const Text(Strings.autopilotOffForGood),
          ),
          TextButton(
            onPressed: _off.busy ? null : () => setState(() => _asking = false),
            child: const Text(Strings.autopilotKeep),
          ),
          if (_off.busy) const LinearProgressIndicator(minHeight: 2),
        ];

  Widget _result(BuildContext context, api.GuidedAutopilotResult result) {
    final colors = SemanticColors.of(context);
    return Padding(
      padding: const EdgeInsets.only(bottom: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                _title(result.candidateId) ?? result.candidateId,
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
              switch (result.suitable) {
                true => StatusChip(Strings.autopilotPassed, color: colors.positive),
                false => StatusChip(Strings.guidedNotPassed, color: colors.negative),
                // The test could not be repeated: neither a pass nor a failure.
                null => StatusChip(Strings.unknownAmount, color: colors.warning),
              },
            ],
          ),
          Text(result.plain),
          if (result.worstFallPct != null) Text(Strings.autopilotFall(Strings.percent(result.worstFallPct))),
          if (result.testedTo != null) Text(Strings.autopilotTestedTo(Strings.day(result.testedTo!))),
        ],
      ),
    );
  }
}

/// The guided start a bot belongs to, opened from that bot. The plan does not say on which
/// account its bots run; the bot does.
class BotAutopilotScreen extends StatefulWidget {
  const BotAutopilotScreen({super.key, required this.session, required this.accountId, required this.guidedStartId});

  final SessionController session;
  final String accountId;
  final String guidedStartId;

  @override
  State<BotAutopilotScreen> createState() => _BotAutopilotScreenState();
}

class _BotAutopilotScreenState extends State<BotAutopilotScreen> {
  late final _account = Loader(widget.session, () => widget.session.backend.account(widget.accountId));

  @override
  void initState() {
    super.initState();
    _account.load();
  }

  @override
  void dispose() {
    _account.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _account,
    builder: (context, _) {
      final account = _account.value?.$1;
      if (account != null) {
        return GuidedStartScreen(session: widget.session, account: account, guidedStartId: widget.guidedStartId);
      }
      return Scaffold(
        appBar: AppBar(title: const Text(Strings.guidedStart)),
        body: SafeArea(
          child: _account.failure == null
              ? const LinearProgressIndicator(minHeight: 2)
              : FailureView(failure: _account.failure!, onRetry: _account.load),
        ),
      );
    },
  );
}

/// A guided start for a person who has not said on which account: the first paper account in
/// rupees, or none, and then the guided start makes one.
class GuidedStartEntry extends StatefulWidget {
  const GuidedStartEntry({super.key, required this.session});

  final SessionController session;

  @override
  State<GuidedStartEntry> createState() => _GuidedStartEntryState();
}

class _GuidedStartEntryState extends State<GuidedStartEntry> {
  late final _accounts = Loader(widget.session, widget.session.backend.allAccounts);

  @override
  void initState() {
    super.initState();
    _accounts.load();
  }

  @override
  void dispose() {
    _accounts.dispose();
    super.dispose();
  }

  static bool _fits(api.Account a) =>
      a.kind == api.AccountKind.PAPER && a.baseCurrency == 'INR' && a.status != api.AccountStatusEnum.CLOSED;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _accounts,
    builder: (context, _) {
      final accounts = _accounts.value?.$1;
      if (accounts != null) {
        return GuidedStartScreen(session: widget.session, account: accounts.where(_fits).firstOrNull);
      }
      return Scaffold(
        appBar: AppBar(title: const Text(Strings.guidedStart)),
        body: SafeArea(
          child: _accounts.failure == null
              ? const LinearProgressIndicator(minHeight: 2)
              : FailureView(failure: _accounts.failure!, onRetry: _accounts.load),
        ),
      );
    },
  );
}
