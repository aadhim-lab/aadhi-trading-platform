import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strategies/guided_start.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'emergency_stop.dart';
import 'evidence_card.dart';
import 'risk.dart';

/// From two answers to a bot, for somebody who has never made one. The server sets the
/// limits, tests its strategies and names at most one; the person sees every result and
/// confirms once. Closes with the started bot.
class GuidedStartScreen extends StatefulWidget {
  const GuidedStartScreen({super.key, required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<GuidedStartScreen> createState() => _GuidedStartScreenState();
}

class _GuidedStartScreenState extends State<GuidedStartScreen> {
  final _amount = TextEditingController(text: '10000');
  late final _submission = Submission(widget.session);
  late final _policy = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.riskPolicy(widget.account.accountId)),
  );
  String _lossPct = '10';

  api.GuidedStartPlan? _plan;
  Loader<api.GuidedStartPlan>? _progress;

  /// How far each confirmed candidate of this plan has come. Kept here, so that leaving the
  /// confirmation and coming back does not ask for a second permission or make a second bot.
  final _steps = <String, GuidedStartSteps>{};
  ForegroundTimer? _timer;

  @override
  void initState() {
    super.initState();
    _policy.load();
  }

  @override
  void dispose() {
    _stopFollowing();
    _forgetSteps();
    _amount.dispose();
    _submission.dispose();
    _policy.dispose();
    super.dispose();
  }

  void _forgetSteps() {
    for (final steps in _steps.values) {
      steps.dispose();
    }
    _steps.clear();
  }

  void _stopFollowing() {
    _timer?.dispose();
    _timer = null;
    _progress?.dispose();
    _progress = null;
  }

  static bool _testing(api.GuidedStartPlan? plan) => plan?.status == api.GuidedStartPlanStatusEnum.TESTING;

  Future<void> _test() async {
    FocusScope.of(context).unfocus();
    final amount = TypedNumber.clean(_amount.text);
    final plan = await _submission.send(
      (amount, _lossPct),
      (key) => widget.session.backend.planGuidedStart(
        amount: api.Money(amount: amount, currency: 'INR'),
        maxLossPct: _lossPct,
        key: key,
      ),
    );
    if (!mounted || plan == null) return;
    setState(() => _plan = plan);
    if (_testing(plan)) _follow(plan.guidedStartId);
  }

  void _follow(String id) {
    final progress = _progress = Loader(widget.session, () => widget.session.backend.guidedStartPlan(id));
    progress.addListener(() {
      if (progress.loading) return;
      setState(() => _plan = progress.value?.$1 ?? _plan);
      if (!_testing(_plan)) {
        _timer?.dispose();
        _timer = null;
      }
    });
    _timer = ForegroundTimer(const Duration(milliseconds: 1500), () {
      if (!progress.loading) progress.load();
    });
  }

  void _again() {
    _stopFollowing();
    _forgetSteps();
    setState(() => _plan = null);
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
    if (mounted) await _policy.load();
  }

  Future<void> _confirm(api.GuidedStartPlan plan, api.GuidedStartCandidate candidate, {required bool practice}) async {
    final navigator = Navigator.of(context);
    final steps = _steps[candidate.candidateId] ??= GuidedStartSteps(
      widget.session,
      account: widget.account,
      plan: plan,
      candidate: candidate,
      practice: practice,
    );
    final bot = await navigator.push(
      MaterialPageRoute<api.Bot>(
        builder: (_) => _ConfirmScreen(
          session: widget.session,
          account: widget.account,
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
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.guidedStart),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        // The answer is read from its top, not from where the button was.
        key: ValueKey(_plan == null),
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_submission, _policy, _amount]),
          builder: (context, _) {
            final plan = _plan;
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(widget.account.name, style: Theme.of(context).textTheme.titleLarge),
                if (plan == null) ..._questions(context) else ..._answer(context, plan),
              ],
            );
          },
        ),
      ),
    ),
  );

  List<Widget> _questions(BuildContext context) {
    const gap = SizedBox(height: 16);
    if (widget.account.baseCurrency != 'INR') return const [gap, WarningNote(Strings.guidedOnlyRupees)];
    final busy = _submission.busy;
    final policy = _policy.value;
    final amountOk = TypedNumber.isPositive(TypedNumber.clean(_amount.text));
    return [
      const Text(Strings.guidedStartIntro),
      if (_policy.failure != null) FailureView(failure: _policy.failure!, onRetry: _policy.load, compact: true),
      if (policy == null && _policy.loading) const LinearProgressIndicator(minHeight: 2),
      if (policy != null && policy.$1 == null) ...[
        const WarningNote(Strings.guidedNoLimits),
        FilledButton(onPressed: _openRisk, child: const Text(Strings.guidedToRisk)),
      ],
      if (policy?.$1 != null)
        _Part(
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
            if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
            gap,
            FilledButton(onPressed: busy || !amountOk ? null : _test, child: const Text(Strings.guidedTest)),
            if (busy) const LinearProgressIndicator(minHeight: 2),
          ],
        ),
    ];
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
    return [
      _LimitsCard(plan.limits),
      _Part(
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
          if (suggested != null) ...[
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
      _Part(
        title: Strings.guidedTried(plan.candidatesTried),
        simulated: true,
        children: [
          for (final candidate in plan.candidates) _CandidateTile(candidate, suggested: candidate == suggested),
        ],
      ),
      if (practice != null)
        _Part(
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
      TextButton(onPressed: _again, child: const Text(Strings.guidedAgain)),
      const Text(Strings.guidedAgainDetail, textAlign: TextAlign.center),
    ];
  }
}

/// A titled part of the page.
class _Part extends StatelessWidget {
  const _Part({required this.title, required this.children, this.simulated = false});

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
  Widget build(BuildContext context) => _Part(
    title: Strings.guidedLimits,
    simulated: true,
    children: [
      ValueRow(Strings.guidedAmount, Strings.money(limits.capital)),
      ValueRow(Strings.guidedLossAccepted, Strings.money(limits.possibleLoss)),
      ValueRow(Strings.guidedStop, Strings.guidedBelowCost(Strings.percent(limits.stopLossPct))),
      ValueRow(Strings.guidedLossLimit, Strings.money(limits.lossLimit)),
      const SizedBox(height: 8),
      Text(limits.statement),
    ],
  );
}

/// One tested strategy, whether it passed or not: every check first, the figures on request.
class _CandidateTile extends StatelessWidget {
  const _CandidateTile(this.candidate, {required this.suggested});

  final api.GuidedStartCandidate candidate;
  final bool suggested;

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
        if (tested)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: const Text(Strings.guidedFigures),
            children: _figures(candidate),
          ),
      ],
    );
  }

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
    required this.account,
    required this.plan,
    required this.candidate,
    required this.practice,
    required this.steps,
  });

  final SessionController session;
  final api.Account account;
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
    final state = await _steps.run(botName: name);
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
            listenable: Listenable.merge([_detail, _steps.submission]),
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
        onPressed: _running || !ready || !_agreed ? null : _go,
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
