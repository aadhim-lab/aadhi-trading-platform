import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strategies/evidence.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'backtest.dart';

/// What a strategy version was tested on, against what, at which risk, and what that leaves open.
class EvidenceCard extends StatefulWidget {
  const EvidenceCard({super.key, required this.session, required this.strategyId, required this.versions});

  final SessionController session;
  final String strategyId;

  /// The versions to choose from, oldest first.
  final List<api.StrategyVersion> versions;

  @override
  State<EvidenceCard> createState() => EvidenceCardState();
}

class EvidenceCardState extends State<EvidenceCard> {
  int _pages = 1;
  String? _chosen;
  late final _results = Loader(widget.session, () => readResults(widget.session.backend, widget.strategyId, _pages));
  late final _costModels = Loader(widget.session, widget.session.backend.costModels);

  @override
  void initState() {
    super.initState();
    _results.load();
    _costModels.load();
  }

  @override
  void dispose() {
    _results.dispose();
    _costModels.dispose();
    super.dispose();
  }

  /// Reads the results again, for a screen that knows there may be new ones.
  Future<void> reload() => _results.load();

  @override
  Widget build(BuildContext context) {
    final version =
        widget.versions.where((v) => v.strategyVersionId == _chosen).firstOrNull ?? widget.versions.lastOrNull;
    if (version == null) return const SizedBox.shrink();
    return LoaderCard<StrategyResults>(
      title: Strings.evidenceCard,
      simulated: true,
      loader: _results,
      builder: (context, results) {
        final evidence = Evidence.of(version.strategyVersionId, results.checks, results.tests);
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (widget.versions.length > 1)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 8),
                child: DropdownButtonFormField<String>(
                  key: ValueKey(version.strategyVersionId),
                  initialValue: version.strategyVersionId,
                  isExpanded: true,
                  decoration: const InputDecoration(labelText: Strings.evidenceFor, border: OutlineInputBorder()),
                  items: [
                    for (final v in widget.versions.reversed)
                      DropdownMenuItem(value: v.strategyVersionId, child: Text(Strings.version(v.version))),
                  ],
                  onChanged: (id) => setState(() => _chosen = id),
                ),
              ),
            if (evidence == null)
              ..._nothing(version, more: results.more)
            else
              ..._evidence(context, evidence, version),
          ],
        );
      },
    );
  }

  List<Widget> _nothing(api.StrategyVersion version, {required bool more}) => [
    Text(more ? Strings.noRecentEvidence(version.version) : Strings.noEvidence(version.version)),
    const Text(Strings.otherVersionsDoNotCount),
    if (more)
      Align(
        alignment: AlignmentDirectional.centerStart,
        child: TextButton(
          onPressed: _results.loading
              ? null
              : () {
                  _pages++;
                  _results.load();
                },
          child: const Text(Strings.lookFurtherBack),
        ),
      ),
    const SizedBox(height: 8),
    ..._ruleLimits(version.spec),
  ];

  List<Widget> _evidence(BuildContext context, Evidence evidence, api.StrategyVersion version) {
    final metrics = evidence.metrics;
    final test = evidence.test;
    return [
      Align(alignment: AlignmentDirectional.centerStart, child: _EvidenceChip(evidence)),
      const SizedBox(height: 8),
      if (evidence.reason != null) Text(evidence.reason!),
      SharingNotice(evidence.sharingNotice),
      Text(
        Strings.evidenceFrom(version.version, check: evidence.isCheck),
        style: Theme.of(context).textTheme.bodySmall,
      ),
      if (test != null)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) =>
                    BacktestScreen(session: widget.session, backtestId: test.backtestId, version: version.version),
              ),
            ),
            child: const Text(Strings.seeAllResults),
          ),
        ),
      const _Heading(Strings.testData),
      if (evidence.instrumentIds.isEmpty) const ValueRow(Strings.instrument, Strings.notRecorded),
      for (final id in evidence.instrumentIds)
        InstrumentBuilder(
          backend: widget.session.backend,
          id: id,
          builder: (context, instrument) => ValueRow(Strings.instrument, instrument?.symbol ?? id),
        ),
      ValueRow(Strings.period, Strings.range(Strings.day(evidence.from), Strings.day(evidence.to))),
      ValueRow(Strings.prices, evidence.source == null ? Strings.notRecorded : Strings.dataSource(evidence.source!)),
      ValueRow(Strings.seenWhileTuning, evidence.unseen ? Strings.no : Strings.possibly),
      _Hash(Strings.dataVersion, evidence.dataset),
      _Hash(Strings.rulesVersion, version.specHash),
      ValueRow(Strings.testEngine, evidence.engine ?? Strings.notRecorded),
      const _Heading(Strings.againstSimpler),
      ValueRow(Strings.strategyAfterCosts, Strings.percent(metrics.returnPct)),
      ValueRow(
        Strings.likelyRange,
        metrics.returnLowPct == null || metrics.returnHighPct == null
            ? Strings.unknownAmount
            : Strings.range(Strings.percent(metrics.returnLowPct), Strings.percent(metrics.returnHighPct)),
      ),
      ValueRow(Strings.buyingAndHolding, Strings.percent(metrics.benchmarkReturnPct)),
      ValueRow(Strings.keepingCash, Strings.percent(metrics.cashReturnPct)),
      if (evidence.baseline != null) ValueRow(Strings.hadToBeat, Strings.evaluationBaseline(evidence.baseline!)),
      // The name is a help: without it the version itself is shown.
      ListenableBuilder(
        listenable: _costModels,
        builder: (context, _) => ValueRow(
          Strings.costsAssumed,
          _costModels.value?.$1.where((m) => m.version == evidence.costs).firstOrNull?.title ??
              evidence.costs ??
              Strings.notRecorded,
        ),
      ),
      const _Heading(Strings.risk),
      ValueRow(Strings.largestFall, Strings.percent(metrics.maxDrawdownPct)),
      ValueRow(Strings.largestFallHolding, Strings.percent(metrics.benchmarkMaxDrawdownPct)),
      ValueRow(Strings.yearlySwings, Strings.percent(metrics.volatilityPct)),
      ValueRow(
        Strings.doubledCosts,
        metrics.stressedNetPnl == null ? Strings.unknownAmount : Strings.signedMoney(metrics.stressedNetPnl).$1,
      ),
      ValueRow(Strings.timeAtRisk, Strings.percent(metrics.exposurePct)),
      const _Heading(Strings.limits),
      ..._ruleLimits(version.spec),
      for (final limit in [
        Strings.restsOnTrades(metrics.trades),
        if (!evidence.unseen) Strings.judgedOnTuned,
        if (evidence.before > 0) Strings.triedBefore(evidence.before, check: evidence.isCheck),
        if (metrics.capacityEstimate != null) Strings.tooLargeBeyond(Strings.money(metrics.capacityEstimate)),
        if ((metrics.unpaidPurchases ?? 0) > 0) Strings.unpaidPurchases(metrics.unpaidPurchases!),
        Strings.pastIsPast,
      ])
        Padding(
          padding: const EdgeInsets.only(top: 4),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const ExcludeSemantics(child: Text('•  ')),
              Expanded(child: Text(limit)),
            ],
          ),
        ),
      if (evidence.source == api.DataSource.SYNTHETIC) const WarningNote(Strings.syntheticWarning),
    ];
  }

  /// The protective exits written in the rules. Their absence is said, not left out.
  static List<Widget> _ruleLimits(Spec spec) {
    String? at(String path) => switch (readPath(spec, path)) {
      final String text => text,
      final num number => '$number',
      _ => null,
    };
    final stop = at('risk.stop_loss_pct');
    final trailing = at('risk.trailing_stop_pct');
    final even = at('risk.breakeven_after_pct');
    final partAt = at('risk.first_target.rise_pct');
    final part = at('risk.first_target.sell_pct');
    final target = at('risk.take_profit_pct');
    return [
      if (stop != null) ValueRow(Strings.sellsAfterFall, Strings.percent(stop)),
      if (trailing != null) ValueRow(Strings.sellsAfterFallFromTop, Strings.percent(trailing)),
      if (even != null) ValueRow(Strings.movesStopToCost, Strings.percent(even)),
      if (partAt != null) ValueRow(Strings.sellsPartAfterRise, Strings.percent(partAt)),
      if (part != null) ValueRow(Strings.partSoldThen, Strings.percent(part)),
      if (target != null) ValueRow(Strings.sellsAfterRise, Strings.percent(target)),
      if (stop == null && trailing == null) const Text(Strings.noStopLoss),
    ];
  }
}

class _EvidenceChip extends StatelessWidget {
  const _EvidenceChip(this.evidence);

  final Evidence evidence;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final neutral = Theme.of(context).colorScheme.outline;
    if (evidence.checkStatus case final status?) {
      return StatusChip(
        Strings.evaluationStatus(status),
        color: switch (status) {
          api.ExperimentResultStatusEnum.AWAITING_SIGN_OFF => colors.warning,
          api.ExperimentResultStatusEnum.PASSED => colors.positive,
          api.ExperimentResultStatusEnum.FAILED => colors.negative,
          _ => neutral,
        },
      );
    }
    final test = evidence.test!;
    return test.assessment == null ? StatusChip(Strings.notJudged, color: neutral) : BacktestChip(test);
  }
}

class _Heading extends StatelessWidget {
  const _Heading(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 16, bottom: 4),
    child: Semantics(header: true, child: Text(text, style: Theme.of(context).textTheme.titleSmall)),
  );
}

/// A long fingerprint, shortened. Pressing it longer shows all of it.
class _Hash extends StatelessWidget {
  const _Hash(this.label, this.value);

  final String label;
  final String? value;

  @override
  Widget build(BuildContext context) => value == null
      ? ValueRow(label, Strings.notRecorded)
      : Tooltip(message: value, child: ValueRow(label, Strings.shorten(value!)));
}
