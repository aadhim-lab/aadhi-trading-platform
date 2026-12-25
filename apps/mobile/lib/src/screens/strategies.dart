import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'backtest.dart';
import 'backtest_form.dart';
import 'emergency_stop.dart';
import 'evidence_card.dart';
import 'strategy_form.dart';
import 'version_review.dart';

/// The workspace's strategies: their rules, their tests on past prices, and stopping one.
class StrategiesSection extends StatefulWidget {
  const StrategiesSection({super.key, required this.session});

  final SessionController session;

  @override
  State<StrategiesSection> createState() => _StrategiesSectionState();
}

class _StrategiesSectionState extends State<StrategiesSection> {
  static const _page = 50;

  int _limit = _page;
  late final _strategies = Loader(widget.session, () => widget.session.backend.strategies(limit: _limit));

  @override
  void initState() {
    super.initState();
    _strategies.load();
  }

  @override
  void dispose() {
    _strategies.dispose();
    super.dispose();
  }

  Future<void> _open(String strategyId) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => StrategyScreen(session: widget.session, strategyId: strategyId),
      ),
    );
    if (mounted) await _strategies.load();
  }

  Future<void> _new() async {
    final created = await Navigator.of(context)
        .push(MaterialPageRoute<String>(builder: (_) => NewStrategyScreen(session: widget.session)));
    if (!mounted) return;
    // Without an answer the strategy may still have been saved, so the list is read again.
    created == null ? await _strategies.load() : await _open(created);
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _strategies.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.strategiesIntro),
          if (widget.session.me?.buildsStrategies ?? false) ...[
            const SizedBox(height: 16),
            FilledButton(onPressed: _new, child: const Text(Strings.newStrategy)),
          ],
          LoaderCard<api.StrategyPage>(
            title: Strings.strategies,
            loader: _strategies,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (page.items.isEmpty) ...[
                  const Text(Strings.noStrategies, style: TextStyle(fontWeight: FontWeight.w600)),
                  const Text(Strings.noStrategiesDetail),
                ],
                for (final strategy in page.items)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    onTap: () => _open(strategy.strategyId),
                    title: Text(strategy.name),
                    subtitle: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(Strings.strategyKind(strategy.kind)),
                        const SizedBox(height: 4),
                        _StatusChip(strategy.status),
                      ],
                    ),
                    trailing: const Icon(Icons.chevron_right),
                  ),
                if (page.nextCursor != null && _limit < 500)
                  TextButton(
                    onPressed: _strategies.loading
                        ? null
                        : () {
                            _limit += _page;
                            _strategies.load();
                          },
                    child: const Text(Strings.loadMore),
                  ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

class _StatusChip extends StatelessWidget {
  const _StatusChip(this.status);

  final api.StrategyStatus status;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    return StatusChip(
      Strings.strategyStatus(status),
      color: switch (status) {
        api.StrategyStatus.VALIDATED => colors.positive,
        api.StrategyStatus.SUSPENDED => colors.negative,
        _ => Theme.of(context).colorScheme.outline,
      },
    );
  }
}

class StrategyScreen extends StatefulWidget {
  const StrategyScreen({super.key, required this.session, required this.strategyId});

  final SessionController session;
  final String strategyId;

  @override
  State<StrategyScreen> createState() => _StrategyScreenState();
}

class _StrategyScreenState extends State<StrategyScreen> {
  static const _page = 25;

  int _limit = _page;
  late final _strategy = Loader(widget.session, () => widget.session.backend.strategy(widget.strategyId));
  late final _tests = Loader(widget.session, () => widget.session.backend.backtests(widget.strategyId, limit: _limit));

  late final _version = Submission(widget.session);
  final _evidence = GlobalKey<EvidenceCardState>();

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  @override
  void dispose() {
    _version.dispose();
    _strategy.dispose();
    _tests.dispose();
    super.dispose();
  }

  Future<void> _refresh() => Future.wait([_strategy.load(), _tests.load(), ?_evidence.currentState?.reload()]);

  /// Reads everything again on the way back: a stop without an answer may have worked.
  Future<void> _open(Widget screen) async {
    await Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));
    if (mounted) await _refresh();
  }

  Future<void> _test(api.Strategy strategy, api.StrategyVersion version) async {
    final started = await Navigator.of(context).push(
      MaterialPageRoute<api.Backtest>(
        builder: (_) =>
            BacktestFormScreen(session: widget.session, version: version, heldOut: strategy.holdoutFrom != null),
      ),
    );
    if (!mounted) return;
    if (started == null) return _refresh();
    await _open(BacktestScreen(session: widget.session, backtestId: started.backtestId, version: version.version));
  }

  Future<void> _saveFirst(String strategyId, Map<String, Object> spec) async {
    final backend = widget.session.backend;
    final saved = await _version.send(strategyId, (key) => backend.createStrategyVersion(strategyId, spec, key: key));
    if (mounted && saved != null) await _refresh();
  }

  /// The research service enforces this.
  bool _maySuspend(api.Strategy strategy) {
    final me = widget.session.me;
    return me != null &&
        strategy.status != api.StrategyStatus.SUSPENDED &&
        (me.canSetLimits || me.user.userId == strategy.createdBy);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.strategy),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: RefreshIndicator(
        onRefresh: _refresh,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: ListenableBuilder(
            listenable: _strategy,
            builder: (context, _) {
              final strategy = _strategy.value?.$1;
              return Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (strategy != null) ...[
                    Text(strategy.name, style: Theme.of(context).textTheme.titleLarge),
                    const SizedBox(height: 8),
                    Wrap(
                      spacing: 8,
                      runSpacing: 4,
                      children: [
                        StatusChip(Strings.strategyKind(strategy.kind), color: Theme.of(context).colorScheme.outline),
                        _StatusChip(strategy.status),
                      ],
                    ),
                  ],
                  LoaderCard<api.Strategy>(title: Strings.theRules, loader: _strategy, builder: _rules),
                  if (strategy != null && strategy.versions.isNotEmpty) ...[
                    ApprovalCard(
                      session: widget.session,
                      strategy: strategy,
                      onChanged: _refresh,
                      onReview: (version) =>
                          _open(VersionReviewScreen(session: widget.session, versionId: version.strategyVersionId)),
                    ),
                    EvidenceCard(
                      key: _evidence,
                      session: widget.session,
                      strategyId: strategy.strategyId,
                      versions: strategy.versions,
                    ),
                  ],
                  LoaderCard<api.BacktestPage>(
                    title: Strings.testsSoFar,
                    simulated: true,
                    loader: _tests,
                    builder: (context, page) => _testList(context, page, strategy),
                  ),
                ],
              );
            },
          ),
        ),
      ),
    ),
  );

  Widget _rules(BuildContext context, api.Strategy strategy) {
    final small = Theme.of(context).textTheme.bodySmall;
    final latest = strategy.versions.lastOrNull;
    final draft = strategy.draftSpec;
    final mayBuild = widget.session.me?.buildsStrategies ?? false;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(strategy.summary == null ? Strings.noSummary : Strings.readableSummary(strategy.summary!)),
        const SizedBox(height: 8),
        Text(latest == null ? Strings.noVersion : Strings.versionSaved(latest.version, latest.createdAt), style: small),
        if (strategy.holdoutFrom != null) Text(Strings.heldBack(strategy.holdoutFrom!), style: small),
        if (mayBuild && latest == null && draft != null)
          ListenableBuilder(
            listenable: _version,
            builder: (context, _) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const SizedBox(height: 8),
                const Text(Strings.saveFirstVersionDetail),
                if (_version.failure != null) FailureView(failure: _version.failure!, compact: true),
                FilledButton(
                  onPressed: _version.busy ? null : () => _saveFirst(strategy.strategyId, draft),
                  child: const Text(Strings.saveFirstVersion),
                ),
                if (_version.busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          ),
        if (mayBuild && latest != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: FilledButton(onPressed: () => _test(strategy, latest), child: const Text(Strings.testOnPast)),
          ),
        Wrap(
          children: [
            if (mayBuild && draft != null)
              TextButton(
                onPressed: () => _open(ChangeRulesScreen(session: widget.session, strategy: strategy)),
                child: const Text(Strings.changeTheRules),
              ),
            if (_maySuspend(strategy))
              TextButton(
                onPressed: () => _open(_SuspendScreen(session: widget.session, strategy: strategy)),
                child: const Text(Strings.suspend),
              ),
          ],
        ),
      ],
    );
  }

  Widget _testList(BuildContext context, api.BacktestPage page, api.Strategy? strategy) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      if (page.items.isEmpty) ...[
        const Text(Strings.notTested, style: TextStyle(fontWeight: FontWeight.w600)),
        const Text(Strings.notTestedDetail),
      ],
      for (final notice in {for (final test in page.items) ?test.sharingNotice}) SharingNotice(notice),
      for (final test in page.items)
        ListTile(
          contentPadding: EdgeInsets.zero,
          onTap: () => _open(
            BacktestScreen(session: widget.session, backtestId: test.backtestId, version: _versionOf(strategy, test)),
          ),
          title: Text(Strings.moment(test.createdAt)),
          subtitle: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('${Strings.version(_versionOf(strategy, test))}, ${Strings.testKind(test.request.mode)}'),
              if (test.outOfSample ?? test.inSample case final judged?)
                Text('${Strings.afterCostsResult}: ${Strings.signedMoney(judged.netPnl).$1}'),
              const SizedBox(height: 4),
              BacktestChip(test),
            ],
          ),
          trailing: const Icon(Icons.chevron_right),
        ),
      if (page.nextCursor != null && _limit < 500)
        TextButton(
          onPressed: _tests.loading
              ? null
              : () {
                  _limit += _page;
                  _tests.load();
                },
          child: const Text(Strings.loadMore),
        ),
    ],
  );

  /// The number of the version a test ran on: its result belongs to those rules and no others.
  static int? _versionOf(api.Strategy? strategy, api.Backtest test) =>
      strategy?.versions.where((v) => v.strategyVersionId == test.request.strategyVersionId).firstOrNull?.version;
}

class _SuspendScreen extends StatefulWidget {
  const _SuspendScreen({required this.session, required this.strategy});

  final SessionController session;
  final api.Strategy strategy;

  @override
  State<_SuspendScreen> createState() => _SuspendScreenState();
}

class _SuspendScreenState extends State<_SuspendScreen> {
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _submission.dispose();
    super.dispose();
  }

  Future<void> _suspend() async {
    final id = widget.strategy.strategyId;
    final done = await _submission.send(id, (key) => widget.session.backend.suspendStrategy(id, key: key));
    if (mounted && done != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.suspendTitle),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: _submission,
        builder: (context, _) => SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(Strings.suspendDetail(widget.strategy.name)),
              if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
              const SizedBox(height: 16),
              FilledButton(
                style: dangerButton(context),
                onPressed: _submission.busy ? null : _suspend,
                child: const Text(Strings.suspendStrategy),
              ),
              if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
              TextButton(
                onPressed: _submission.busy ? null : () => Navigator.of(context).pop(),
                child: const Text(Strings.keepIt),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}
