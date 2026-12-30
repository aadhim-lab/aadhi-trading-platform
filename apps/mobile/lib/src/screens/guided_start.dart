import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../risk/authority.dart';
import '../risk/start_limits.dart';
import '../session/session_controller.dart';
import '../strategies/guided_autopilot.dart';
import '../strategies/guided_start.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'careful_limits.dart';
import 'emergency_stop.dart';
import 'evidence_card.dart';
import 'guided_autopilot.dart';
import 'risk.dart';

/// From two answers to a bot, for somebody who has never made one. The server sets the
/// limits, tests its strategies and names at most one; the person sees every result and
/// confirms once. After that the plan runs by itself, or one bot of the person's own choice
/// does: then this closes with the started bot.
class GuidedStartScreen extends StatefulWidget {
  const GuidedStartScreen({super.key, required this.session, this.account, this.guidedStartId});

  final SessionController session;

  /// Null for a person who has no paper account in rupees yet. The first press then makes one.
  final api.Account? account;

  /// A guided start made before, to open instead of the questions.
  final String? guidedStartId;

  @override
  State<GuidedStartScreen> createState() => _GuidedStartScreenState();
}

class _GuidedStartScreenState extends State<GuidedStartScreen> {
  final _amount = TextEditingController(text: '10000');
  late final _submission = Submission(widget.session);
  late api.Account? _account = widget.account;

  /// Read once there is a plan: what careful limits are depends on its amount.
  late final _limits = Loader(
    widget.session,
    () => StartLimits.read(widget.session, _account!.accountId, amount: _plan!.limits.capital.amount),
  );

  /// Starts made before, so that one that was left can be gone on with.
  late final _earlier = Loader(widget.session, widget.session.backend.guidedStarts);
  String _lossPct = '10';

  api.GuidedStartPlan? _plan;
  Loader<api.GuidedStartPlan>? _progress;

  /// A plan made before is being read and nothing of it is known yet.
  late bool _opening = widget.guidedStartId != null;

  /// How far each confirmed candidate of this plan has come. Kept here, so that leaving the
  /// confirmation and coming back does not ask for a second permission or make a second bot.
  final _steps = <String, GuidedStartSteps>{};

  /// The same for the plan running by itself.
  AutopilotSteps? _autopilot;
  bool _settingUp = false;

  /// The person asked for one bot of their own choice instead of the autopilot.
  bool _oneBot = false;
  ForegroundTimer? _timer;
  Duration? _pace;

  @override
  void initState() {
    super.initState();
    if (widget.guidedStartId != null) {
      _follow(widget.guidedStartId!);
      _progress!.load();
    } else {
      _earlier.load();
    }
  }

  @override
  void dispose() {
    _stopFollowing();
    _forgetSteps();
    _amount.dispose();
    _submission.dispose();
    _limits.dispose();
    _earlier.dispose();
    super.dispose();
  }

  void _forgetSteps() {
    for (final steps in _steps.values) {
      steps.dispose();
    }
    _steps.clear();
    _autopilot?.dispose();
    _autopilot = null;
  }

  void _stopFollowing() {
    _setPace(null);
    _progress?.dispose();
    _progress = null;
  }

  static bool _testing(api.GuidedStartPlan? plan) => plan?.status == api.GuidedStartPlanStatusEnum.TESTING;

  Future<void> _test() async {
    FocusScope.of(context).unfocus();
    final amount = TypedNumber.clean(_amount.text);
    if (_account == null && !await _openAccount(amount)) return;
    final plan = await _submission.send(
      (amount, _lossPct),
      (key) => widget.session.backend.planGuidedStart(
        amount: api.Money(amount: amount, currency: 'INR'),
        maxLossPct: _lossPct,
        key: key,
      ),
    );
    if (!mounted || plan == null) return;
    _follow(plan.guidedStartId);
    _take(plan);
    // The offer that follows depends on them, and somebody may have changed them meanwhile.
    if (!_limits.loading) _limits.load();
  }

  /// A first account holds a million, or the amount the person wants to use when that is more.
  Future<bool> _openAccount(String amount) async {
    const usual = '1000000';
    final cash = Decimal.parse(amount) > Decimal.parse(usual) ? amount : usual;
    final made = await _submission.send(
      (#account, cash),
      (key) => widget.session.backend.createPaperAccount(
        name: Strings.guidedFirstAccountName,
        startingCash: api.Money(amount: cash, currency: 'INR'),
        key: key,
      ),
    );
    if (!mounted || made == null) return false;
    setState(() => _account = made);
    return true;
  }

  void _goOn(String id) {
    setState(() => _opening = true);
    _follow(id);
    _progress!.load();
  }

  /// The tests take a minute or two. The autopilot decides once a day; it is asked often enough
  /// to show that soon.
  static Duration? _paceOf(api.GuidedStartPlan plan) => _testing(plan)
      ? const Duration(milliseconds: 1500)
      : plan.autopilot?.status == api.GuidedAutopilotStatusEnum.ON
      ? const Duration(minutes: 1)
      : null;

  void _follow(String id) {
    final progress = _progress = Loader(widget.session, () => widget.session.backend.guidedStartPlan(id));
    progress.addListener(() {
      if (progress.loading) return;
      // After a failure the loader still holds its last answer, which may be older than the plan
      // a step has returned since.
      progress.failure == null && progress.value != null ? _take(progress.value!.$1) : setState(() {});
    });
  }

  void _take(api.GuidedStartPlan plan) {
    setState(() {
      _plan = plan;
      _opening = false;
    });
    if (_account != null && _limits.value == null && !_limits.loading) _limits.load();
    _setPace(_paceOf(plan));
  }

  void _setPace(Duration? pace) {
    if (pace == _pace) return;
    _pace = pace;
    _timer?.dispose();
    _timer = pace == null
        ? null
        : ForegroundTimer(pace, () {
            // Between two steps of the setup the answer would already be old.
            if (!_progress!.loading && !_settingUp) _progress!.load();
          });
  }

  void _again() {
    _stopFollowing();
    _forgetSteps();
    setState(() {
      _plan = null;
      _opening = false;
      _oneBot = false;
    });
    _earlier.load();
  }

  Future<void> _setUp({required bool allowPractice, api.RiskLimits? first}) async {
    final steps = _autopilot ??= AutopilotSteps(widget.session, account: _account!, plan: _plan!);
    setState(() => _settingUp = true);
    final on = await steps.run(allowPractice: allowPractice, first: first);
    // Set or not, what is in force now decides what the next press still has to do.
    if (mounted && first != null) await _limits.load();
    if (!mounted) return;
    setState(() => _settingUp = false);
    // Without an answer the autopilot may be on all the same, so the plan is read in every case.
    on == null ? _progress!.load() : _changed(on);
  }

  /// A step returned the plan as it is now. An answer still on its way is older, so it is asked
  /// for again.
  void _changed(api.GuidedStartPlan plan) {
    _take(plan);
    _progress!.load();
  }

  Future<void> _openRisk() async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          appBar: AppBar(
            title: const Text(Strings.risk),
            actions: [EmergencyStopAction(session: widget.session)],
            bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
          ),
          body: SafeArea(child: RiskSection(session: widget.session)),
        ),
      ),
    );
    if (mounted) await _limits.load();
  }

  Future<void> _confirm(api.GuidedStartPlan plan, api.GuidedStartCandidate candidate, {required bool practice}) async {
    final navigator = Navigator.of(context);
    final steps = _steps[candidate.candidateId] ??= GuidedStartSteps(
      widget.session,
      account: _account!,
      plan: plan,
      candidate: candidate,
      practice: practice,
    );
    final bot = await navigator.push(
      MaterialPageRoute<api.Bot>(
        builder: (_) => _ConfirmScreen(
          session: widget.session,
          limits: _limits,
          onOpenRisk: _openRisk,
          plan: plan,
          candidate: candidate,
          practice: practice,
          steps: steps,
        ),
      ),
    );
    if (mounted && bot != null) navigator.pop(bot);
  }

  @override
  Widget build(BuildContext context) => PopScope(
    // Leaving between two steps would hide which of them were done.
    canPop: !_settingUp,
    child: Scaffold(
      appBar: AppBar(
        title: const Text(Strings.guidedStart),
        actions: [EmergencyStopAction(session: widget.session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          // The answer is read from its top, not from where the button was. So is the autopilot
          // once it is on.
          key: ValueKey((_plan == null, _plan?.autopilot == null)),
          padding: const EdgeInsets.all(16),
          child: ListenableBuilder(
            listenable: Listenable.merge([_submission, _limits, _earlier, _amount]),
            builder: (context, _) {
              final plan = _plan;
              return Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (_account case final account?) Text(account.name, style: Theme.of(context).textTheme.titleLarge),
                  if (plan != null) ..._answer(context, plan) else if (_opening) _reading() else ..._questions(context),
                ],
              );
            },
          ),
        ),
      ),
    ),
  );

  Widget _reading() {
    final failure = _progress?.failure;
    return failure == null
        ? const LinearProgressIndicator(minHeight: 2)
        : FailureView(failure: failure, onRetry: _progress!.load);
  }

  List<Widget> _questions(BuildContext context) {
    const gap = SizedBox(height: 16);
    final account = _account;
    if (account != null && account.baseCurrency != 'INR') return const [gap, WarningNote(Strings.guidedOnlyRupees)];
    if (account == null && !(widget.session.me?.canOpenAccounts ?? false)) {
      return const [gap, WarningNote(Strings.guidedNoAccountRole)];
    }
    final busy = _submission.busy;
    final amountOk = TypedNumber.isPositive(TypedNumber.clean(_amount.text));
    return [
      const Text(Strings.guidedStartIntro),
      ?_resume(busy: busy),
      PartCard(
        title: Strings.guidedQuestions,
        children: [
          TextField(
            controller: _amount,
            enabled: !busy,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: InputDecoration(
              labelText: Strings.guidedAmount,
              helperText: Strings.guidedAmountHint,
              helperMaxLines: 3,
              errorText: amountOk ? null : Strings.aboveZero,
              border: const OutlineInputBorder(),
            ),
          ),
          gap,
          const Text(Strings.guidedLoss, style: TextStyle(fontWeight: FontWeight.w600)),
          const SizedBox(height: 8),
          RadioGroup<String>(
            groupValue: _lossPct,
            onChanged: (chosen) {
              if (!busy && chosen != null) setState(() => _lossPct = chosen);
            },
            child: Column(
              children: [
                for (final MapEntry(key: percent, value: label) in Strings.guidedLosses.entries)
                  RadioListTile<String>(
                    contentPadding: EdgeInsets.zero,
                    value: percent,
                    enabled: !busy,
                    title: Text(label),
                  ),
              ],
            ),
          ),
          const Text(Strings.guidedLossHint),
          gap,
          for (final promise in Strings.guidedPromises) BulletLine(promise),
          gap,
          Text(account == null ? Strings.guidedMakesAccount : Strings.guidedRunsOn(account.name)),
          if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
          gap,
          FilledButton(onPressed: busy || !amountOk ? null : _test, child: const Text(Strings.guidedTest)),
          if (busy) const LinearProgressIndicator(minHeight: 2),
        ],
      ),
    ];
  }

  /// A start that was left before its yes, or that runs now. Without an answer nothing is said:
  /// the questions do not depend on it.
  Widget? _resume({required bool busy}) {
    final starts = _earlier.value?.$1 ?? const <api.GuidedStartSummary>[];
    // Which account the bots run on is not part of a plan, so one is needed to open it.
    if (_account == null || starts.isEmpty) return null;
    final running = starts.where((s) => s.autopilotStatus == api.GuidedStartSummaryAutopilotStatusEnum.ON).firstOrNull;
    final newest = starts.first;
    final left = newest.status != api.GuidedStartSummaryStatusEnum.FAILED && newest.autopilotStatus == null;
    final open = running ?? (left ? newest : null);
    if (open == null) return null;
    final testing = open.status == api.GuidedStartSummaryStatusEnum.TESTING;
    return PartCard(
      title: running != null ? Strings.guidedAutopilotOn : Strings.guidedGoOn,
      children: [
        Text(
          running != null
              ? Strings.guidedGoOnRunning
              : testing
              ? Strings.guidedGoOnTesting
              : Strings.guidedGoOnReady(open.createdAt),
        ),
        const SizedBox(height: 8),
        OutlinedButton(
          onPressed: busy ? null : () => _goOn(open.guidedStartId),
          child: Text(running != null ? Strings.guidedOpenAutopilot : Strings.guidedResume),
        ),
      ],
    );
  }

  List<Widget> _answer(BuildContext context, api.GuidedStartPlan plan) {
    final colors = SemanticColors.of(context);
    api.GuidedStartCandidate? named(String? id) => plan.candidates.where((c) => c.candidateId == id).firstOrNull;
    final done = plan.status == api.GuidedStartPlanStatusEnum.DONE;
    final suggested = done && plan.outcome == api.GuidedStartPlanOutcomeEnum.SUGGESTED
        ? named(plan.suggestedCandidateId)
        : null;
    final practice = done && suggested == null ? named(plan.practiceCandidateId) : null;
    final failure = _progress?.failure;
    final pilot = plan.autopilot;
    // One confirmation at a time: running by itself comes first, one bot of the person's own
    // choice on request. In an organisation a second person approves each version, so there the
    // plan ends at that person.
    final offered =
        pilot == null && done && !_oneBot && (widget.session.me?.decidesAlone ?? false) && mayBeNamed(plan).isNotEmpty;
    final ownChoice = pilot == null && !offered;
    return [
      if (pilot != null)
        AutopilotStatus(
          session: widget.session,
          account: _account!,
          plan: plan,
          pilot: pilot,
          onFinish: () => _setUp(allowPractice: pilot.allowPractice),
          onChanged: _changed,
          running: _settingUp,
          failure: _autopilot?.failure,
          stale: failure,
        ),
      _LimitsCard(plan.limits),
      PartCard(
        title: Strings.guidedDecision,
        simulated: true,
        children: [
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: switch (plan.status) {
              api.GuidedStartPlanStatusEnum.TESTING => StatusChip(Strings.guidedNowTesting, color: colors.warning),
              api.GuidedStartPlanStatusEnum.FAILED => StatusChip(Strings.guidedStopped, color: colors.warning),
              api.GuidedStartPlanStatusEnum.DONE =>
                suggested == null
                    ? StatusChip(Strings.guidedNone, color: colors.warning)
                    : StatusChip(Strings.guidedSuggested, color: colors.positive),
            },
          ),
          const SizedBox(height: 8),
          if (!_testing(plan)) Text(plan.plainReason, style: Theme.of(context).textTheme.bodyLarge),
          if (done && suggested == null) ...[const SizedBox(height: 8), const Text(Strings.guidedNoneDetail)],
          if (_testing(plan)) ...[
            Text(
              Strings.guidedTesting(
                plan.candidates
                    .where(
                      (c) =>
                          c.status == api.GuidedStartCandidateStatusEnum.TESTED ||
                          c.status == api.GuidedStartCandidateStatusEnum.NOT_TESTED,
                    )
                    .length,
                plan.candidatesTried,
              ),
            ),
            const SizedBox(height: 8),
            const LinearProgressIndicator(minHeight: 2),
            if (failure != null) FailureView(failure: failure, onRetry: _progress!.load, compact: true),
          ],
          const SizedBox(height: 8),
          for (final note in plan.notes) BulletLine(note),
          if (ownChoice && suggested != null) ...[
            const SizedBox(height: 16),
            Text(
              Strings.guidedOn(suggested.title, suggested.symbol),
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
            Text(suggested.description),
            const SizedBox(height: 8),
            FilledButton(
              onPressed: () => _confirm(plan, suggested, practice: false),
              child: const Text(Strings.guidedContinue),
            ),
          ],
        ],
      ),
      PartCard(
        title: Strings.guidedTried(plan.candidatesTried),
        simulated: true,
        children: [
          SharingNotice(plan.sharingNotice),
          for (final candidate in plan.candidates)
            _CandidateTile(
              candidate,
              suggested: candidate == suggested,
              folded: plan.candidates.length > _openRows && candidate != suggested,
            ),
        ],
      ),
      if (offered) ...[
        AutopilotConsent(
          session: widget.session,
          plan: plan,
          limits: _limits,
          onOpenRisk: _openRisk,
          onConfirm: ({required allowPractice}) => _setUp(allowPractice: allowPractice, first: _limits.value?.$1.first),
          running: _settingUp,
          failure: _autopilot?.failure,
        ),
        if (suggested != null || practice != null) ...[
          const SizedBox(height: 16),
          OutlinedButton(
            onPressed: _settingUp ? null : () => setState(() => _oneBot = true),
            child: const Text(Strings.autopilotOneBot),
          ),
          const Text(Strings.autopilotOneBotDetail, textAlign: TextAlign.center),
        ],
      ],
      if (ownChoice && practice != null)
        PartCard(
          title: Strings.guidedPractice,
          simulated: true,
          children: [
            Text(Strings.guidedPracticeDetail(practice.title, practice.symbol)),
            const SizedBox(height: 8),
            OutlinedButton(
              onPressed: () => _confirm(plan, practice, practice: true),
              child: const Text(Strings.guidedPracticeAsk),
            ),
          ],
        ),
      const SizedBox(height: 16),
      TextButton(onPressed: _settingUp ? null : _again, child: const Text(Strings.guidedAgain)),
      const Text(Strings.guidedAgainDetail, textAlign: TextAlign.center),
    ];
  }
}

/// A titled part of a guided start.
class PartCard extends StatelessWidget {
  const PartCard({super.key, required this.title, required this.children, this.simulated = false});

  final String title;
  final List<Widget> children;
  final bool simulated;

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(child: Text(title, style: Theme.of(context).textTheme.titleMedium)),
              if (simulated) const SimulatedBadge(),
            ],
          ),
          const SizedBox(height: 8),
          ...children,
        ],
      ),
    ),
  );
}

/// The limits as the server set them. Nothing here is calculated by the app.
class _LimitsCard extends StatelessWidget {
  const _LimitsCard(this.limits);

  final api.GuidedStartLimits limits;

  @override
  Widget build(BuildContext context) => PartCard(
    title: Strings.guidedLimits,
    simulated: true,
    children: [
      ValueRow(Strings.guidedAmount, Strings.money(limits.capital)),
      ValueRow(Strings.guidedLossAccepted, Strings.money(limits.possibleLoss)),
      if (limits.inUsePct case final inUse?)
        ValueRow(Strings.guidedInUse, Strings.guidedOfTheAmount(Strings.percent(inUse))),
      ValueRow(Strings.guidedStop, Strings.guidedBelowCost(Strings.percent(limits.stopLossPct))),
      ValueRow(Strings.guidedLossLimit, Strings.money(limits.lossLimit)),
      const SizedBox(height: 8),
      Text(limits.statement),
    ],
  );
}

/// A longer list shows each strategy with its outcome only; the checks open on request too.
const _openRows = 6;

/// One tested strategy, whether it passed or not: every check first, the figures on request.
class _CandidateTile extends StatelessWidget {
  const _CandidateTile(this.candidate, {required this.suggested, required this.folded});

  final api.GuidedStartCandidate candidate;
  final bool suggested;
  final bool folded;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final tested = candidate.status == api.GuidedStartCandidateStatusEnum.TESTED;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const Divider(height: 24),
        Wrap(
          spacing: 8,
          runSpacing: 4,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Text(
              Strings.guidedOn(candidate.title, candidate.symbol),
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
            Text(Strings.guidedMarket(candidate.market)),
            switch (candidate.status) {
              api.GuidedStartCandidateStatusEnum.TESTED =>
                candidate.suitable ?? false
                    ? StatusChip(
                        suggested ? Strings.guidedPassedSuggested : Strings.guidedPassed,
                        color: colors.positive,
                      )
                    : StatusChip(Strings.guidedNotPassed, color: colors.negative),
              api.GuidedStartCandidateStatusEnum.NOT_TESTED => StatusChip(
                Strings.guidedNotTested,
                color: colors.warning,
              ),
              api.GuidedStartCandidateStatusEnum.WAITING => StatusChip(Strings.guidedWaiting, color: colors.warning),
              api.GuidedStartCandidateStatusEnum.TESTING => StatusChip(Strings.guidedNowTesting, color: colors.warning),
            },
          ],
        ),
        if (candidate.notTestedReason != null) Text(candidate.notTestedReason!),
        if (!folded) ..._checks(colors),
        if (tested)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: Text(folded ? Strings.guidedChecksAndFigures : Strings.guidedFigures),
            children: [if (folded) ..._checks(colors), ..._figures(candidate)],
          ),
      ],
    );
  }

  List<Widget> _checks(SemanticColors colors) => [
    for (final check in candidate.checks)
      Padding(
        padding: const EdgeInsets.only(top: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(
              check.passed ? Icons.check : Icons.close,
              size: 20,
              color: check.passed ? colors.positive : colors.negative,
              semanticLabel: check.passed ? Strings.guidedPassed : Strings.guidedNotPassed,
            ),
            const SizedBox(width: 8),
            Expanded(child: Text(check.plain)),
          ],
        ),
      ),
  ];

  static List<Widget> _figures(api.GuidedStartCandidate c) => [
    if (c.testedFrom != null && c.testedTo != null)
      ValueRow(Strings.period, Strings.range(Strings.day(c.testedFrom!), Strings.day(c.testedTo!))),
    ValueRow(Strings.resultAfterCosts, Strings.signedMoney(c.resultAfterCosts).$1),
    ValueRow(Strings.costs, Strings.money(c.costs)),
    ValueRow(Strings.returnLabel, Strings.percent(c.returnPct)),
    if (c.returnLowPct != null && c.returnHighPct != null)
      ValueRow(Strings.returnRange, Strings.range(Strings.percent(c.returnLowPct), Strings.percent(c.returnHighPct))),
    ValueRow(Strings.buyAndHold, Strings.percent(c.buyAndHoldReturnPct)),
    ValueRow(
      Strings.largestFall,
      c.worstFall == null
          ? Strings.percent(c.worstFallPct)
          : '${Strings.money(c.worstFall)} (${Strings.percent(c.worstFallPct)})',
    ),
    if (c.trades != null) ValueRow(Strings.tradesLabel, '${c.trades}'),
    if (c.attemptsBeforeThis != null) ValueRow(Strings.guidedEarlier, '${c.attemptsBeforeThis}'),
    if (c.dataSource != null) ValueRow(Strings.prices, Strings.dataSource(c.dataSource!)),
    if (c.dataSource == api.DataSource.SYNTHETIC) const WarningNote(Strings.syntheticWarning),
    if (c.gateReason != null) Text(c.gateReason!),
    const SizedBox(height: 8),
  ];
}

/// Everything the one confirmation covers: the rules, their evidence and the limits.
class _ConfirmScreen extends StatefulWidget {
  const _ConfirmScreen({
    required this.session,
    required this.limits,
    required this.onOpenRisk,
    required this.plan,
    required this.candidate,
    required this.practice,
    required this.steps,
  });

  final SessionController session;

  /// The limits of the account, read by the screen below.
  final Loader<StartLimits> limits;
  final VoidCallback onOpenRisk;
  final api.GuidedStartPlan plan;
  final api.GuidedStartCandidate candidate;
  final bool practice;
  final GuidedStartSteps steps;

  @override
  State<_ConfirmScreen> createState() => _ConfirmScreenState();
}

class _ConfirmScreenState extends State<_ConfirmScreen> {
  GuidedStartSteps get _steps => widget.steps;
  late final _detail = Loader(
    widget.session,
    () => widget.session.backend.strategyVersion(widget.candidate.strategyVersionId),
  );
  bool _agreed = false;
  bool _running = false;

  @override
  void initState() {
    super.initState();
    _detail.load();
  }

  @override
  void dispose() {
    _detail.dispose();
    super.dispose();
  }

  bool get _alone => widget.session.me?.decidesAlone ?? false;

  String get _title => widget.practice ? Strings.guidedStartPractice : Strings.guidedStartBot;

  Future<void> _go() async {
    setState(() => _running = true);
    final name = Strings.guidedBotName(widget.candidate.title, widget.candidate.symbol, practice: widget.practice);
    final first = widget.limits.value?.$1.first;
    final state = await _steps.run(botName: name, first: first);
    if (mounted && first != null) await widget.limits.load();
    if (!mounted) return;
    setState(() => _running = false);
    if (state == GuidedSteps.started) Navigator.of(context).pop(_steps.bot);
  }

  @override
  Widget build(BuildContext context) => PopScope(
    // Leaving between two steps would hide which of them were done.
    canPop: !_running,
    child: Scaffold(
      appBar: AppBar(
        title: Text(_title),
        actions: [EmergencyStopAction(session: widget.session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: ListenableBuilder(
            listenable: Listenable.merge([_detail, _steps.submission, widget.limits]),
            builder: (context, _) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: _parts(context)),
          ),
        ),
      ),
    ),
  );

  List<Widget> _parts(BuildContext context) {
    final candidate = widget.candidate;
    final detail = _detail.value?.$1;
    return [
      Text(Strings.guidedOn(candidate.title, candidate.symbol), style: Theme.of(context).textTheme.titleLarge),
      if (widget.practice) const WarningNote(Strings.guidedPracticeWarning),
      LoaderCard<api.StrategyVersionDetail>(
        title: Strings.whatItDoes,
        loader: _detail,
        builder: (context, detail) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(detail.summary == null ? candidate.description : Strings.readableSummary(detail.summary!)),
            if (candidate.risks.isNotEmpty) ...[
              const SizedBox(height: 8),
              for (final risk in candidate.risks) BulletLine(risk),
            ],
            ExpansionTile(
              tilePadding: EdgeInsets.zero,
              title: const Text(Strings.savedRules),
              children: [for (final (path, value) in listRules(detail.version.spec)) ValueRow(path, value)],
            ),
          ],
        ),
      ),
      if (detail != null)
        EvidenceCard(session: widget.session, strategyId: candidate.strategyId, versions: [detail.version]),
      _LimitsCard(widget.plan.limits),
      const SizedBox(height: 16),
      ..._decision(context, ready: detail != null),
    ];
  }

  List<Widget> _decision(BuildContext context, {required bool ready}) {
    final failure = _steps.submission.failure;
    final state = _steps.state;
    if (state == GuidedSteps.rejected || state == GuidedSteps.changed) {
      return [WarningNote(state == GuidedSteps.rejected ? Strings.guidedRejected : Strings.guidedChanged)];
    }
    final waiting = state == GuidedSteps.waiting;
    final limits = widget.plan.limits;
    final account = widget.limits.value?.$1;
    final words = _alone ? Strings.guidedConfirmAlone : Strings.guidedConfirmTogether;
    return [
      if (waiting) ...[
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: StatusChip(Strings.guidedSecondPerson, color: SemanticColors.of(context).warning),
        ),
        const SizedBox(height: 8),
        const Text(Strings.guidedSecondPersonDetail),
      ] else ...[
        Text(words(limits.permissionDays, Strings.money(limits.capital), Strings.money(limits.lossLimit))),
        if (account != null)
          StartLimitsNote(account, onOpenRisk: widget.onOpenRisk)
        else if (widget.limits.failure != null)
          FailureView(failure: widget.limits.failure!, onRetry: widget.limits.load, compact: true)
        else
          const LinearProgressIndicator(minHeight: 2),
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          value: _agreed,
          onChanged: _running ? null : (agreed) => setState(() => _agreed = agreed ?? false),
          title: Text(widget.practice ? Strings.guidedAgreePractice : Strings.guidedAgree),
          subtitle: const Text(Strings.guidedAgreeHint),
        ),
      ],
      if (failure != null) FailureView(failure: failure, compact: true),
      if (failure != null)
        Text(_steps.bot == null ? Strings.guidedKept : '${Strings.guidedMadeNotStarted} ${Strings.guidedKept}'),
      const SizedBox(height: 16),
      FilledButton(
        onPressed: _running || !ready || !_agreed || (account?.missing ?? true) ? null : _go,
        child: Text(
          waiting
              ? Strings.guidedCheckAgain
              : _alone
              ? _title
              : Strings.guidedAskSecond,
        ),
      ),
      if (_running) const LinearProgressIndicator(minHeight: 2),
    ];
  }
}
