import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/equity_chart.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';

/// What a test showed, or where it is when it has not shown anything yet.
class BacktestChip extends StatelessWidget {
  const BacktestChip(this.test, {super.key});

  final api.Backtest test;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final verdict = test.assessment?.verdict;
    if (verdict == null) {
      return StatusChip(
        Strings.backtestStatus(test.status),
        color: test.status == api.BacktestStatusEnum.FAILED ? colors.negative : Theme.of(context).colorScheme.outline,
      );
    }
    return StatusChip(
      Strings.verdict(verdict),
      color: switch (verdict) {
        api.BacktestVerdict.PASSES_RESEARCH_GATE => colors.positive,
        api.BacktestVerdict.NOT_ENOUGH_EVIDENCE => colors.warning,
        _ => colors.negative,
      },
    );
  }
}

/// One test of a strategy on past prices. It is a research estimate, never a promise.
class BacktestScreen extends StatefulWidget {
  const BacktestScreen({super.key, required this.session, required this.backtestId, this.version});

  final SessionController session;
  final String backtestId;

  /// The number of the strategy version that was tested, when it is known.
  final int? version;

  @override
  State<BacktestScreen> createState() => _BacktestScreenState();
}

class _BacktestScreenState extends State<BacktestScreen> {
  late final _test = Loader(widget.session, () => widget.session.backend.backtest(widget.backtestId));
  late final _curve = Loader(widget.session, () => widget.session.backend.equityCurve(widget.backtestId));
  late final _completed = Loader(widget.session, () => widget.session.backend.backtestTrades(widget.backtestId));
  ForegroundTimer? _timer;

  @override
  void initState() {
    super.initState();
    widget.session.screens.opened(api.ProductScreen.BACKTEST);
    _test.addListener(_follow);
    _test.load();
  }

  @override
  void dispose() {
    _timer?.dispose();
    _test.dispose();
    _curve.dispose();
    _completed.dispose();
    super.dispose();
  }

  /// Reads a running test again until it ends, and its curve once it has one.
  void _follow() {
    final test = _test.value?.$1;
    if (test == null || _test.loading) return;
    if (test.status == api.BacktestStatusEnum.QUEUED || test.status == api.BacktestStatusEnum.RUNNING) {
      _timer ??= ForegroundTimer(const Duration(seconds: 3), () {
        if (!_test.loading && (ModalRoute.of(context)?.isCurrent ?? false)) _test.load();
      });
      return;
    }
    _timer?.dispose();
    _timer = null;
    if (_hasResults(test) && _curve.value == null && !_curve.loading) _curve.load();
  }

  static bool _hasResults(api.Backtest test) =>
      test.status == api.BacktestStatusEnum.SUCCEEDED && test.inSample != null;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.backtest),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: _test,
        builder: (context, _) {
          final test = _test.value?.$1;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_test.failure != null) FailureView(failure: _test.failure!, onRetry: _test.load),
                if (test != null)
                  ..._detail(context, test)
                else if (_test.loading)
                  const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );

  List<Widget> _detail(BuildContext context, api.Backtest test) {
    final theme = Theme.of(context);
    return [
      for (final id in test.request.instrumentIds)
        InstrumentBuilder(
          backend: widget.session.backend,
          id: id,
          builder: (context, instrument) => Text(instrument?.symbol ?? id, style: theme.textTheme.titleLarge),
        ),
      const SizedBox(height: 8),
      Wrap(
        spacing: 8,
        runSpacing: 4,
        children: [
          StatusChip(Strings.backtestStatus(test.status), color: theme.colorScheme.outline),
          if (test.simulated) const SimulatedBadge(),
        ],
      ),
      SharingNotice(test.sharingNotice),
      if (_hasResults(test))
        ..._results(context, test, test.inSample!)
      else
        switch (test.status) {
          api.BacktestStatusEnum.QUEUED => const _Part(children: [Text(Strings.testWaiting)]),
          api.BacktestStatusEnum.RUNNING => const _Part(children: [Text(Strings.testRunning)]),
          _ => _Part(title: Strings.testNotFinished, children: [Text(test.failureReason ?? Strings.noReason)]),
        },
    ];
  }

  List<Widget> _results(BuildContext context, api.Backtest test, api.BacktestMetrics inSample) {
    final small = Theme.of(context).textTheme.bodySmall;
    final assessment = test.assessment;
    final before = test.attemptsBeforeThis ?? 0;
    final request = test.request;
    return [
      if (assessment != null)
        _Part(
          title: Strings.evidenceTitle,
          children: [
            Align(alignment: AlignmentDirectional.centerStart, child: BacktestChip(test)),
            const SizedBox(height: 8),
            Text(assessment.plainReason),
            if (before > 0) WarningNote(Strings.testedBefore(before)),
          ],
        ),
      LoaderCard<api.BacktestEquityCurve>(
        title: Strings.valueOverTime,
        simulated: true,
        loader: _curve,
        builder: _curveView,
      ),
      _Part(
        title: Strings.results,
        children: [
          _MetricsTable(inSample: inSample, outOfSample: test.outOfSample),
          if ((test.outOfSample ?? inSample).capacityEstimate != null) ...[
            const SizedBox(height: 8),
            Text(Strings.capacityNote, style: small),
          ],
          // Each period has its own count, and the table above shows the figures of both.
          for (final (period, metrics) in [
            if (test.outOfSample != null) (Strings.onUnseen, test.outOfSample!),
            (test.outOfSample == null ? null : Strings.onTuned, inSample),
          ])
            if (metrics.unpaidPurchases case final unpaid? when unpaid > 0)
              WarningNote(
                period == null ? Strings.unpaidPurchases(unpaid) : '$period: ${Strings.unpaidPurchases(unpaid)}',
              ),
        ],
      ),
      _trades(),
      if (test.folds.isNotEmpty)
        _Part(title: Strings.stepByStep, children: [for (final fold in test.folds) _fold(context, fold)]),
      _Part(
        title: Strings.howTested,
        children: [
          ValueRow(
            Strings.period,
            Strings.range(Strings.day(request.from), Strings.day(test.effectiveTo ?? request.to)),
          ),
          ValueRow(Strings.rulesTested, Strings.version(widget.version)),
          ValueRow(Strings.startingMoney, Strings.money(request.initialCapital)),
          ValueRow(Strings.candleSize, test.interval?.toString() ?? Strings.notRecorded),
          ValueRow(
            Strings.prices,
            test.dataSource == null ? Strings.notRecorded : Strings.dataSource(test.dataSource!),
          ),
          ValueRow(Strings.costsAssumed, test.costModel?.title ?? request.costModelVersion),
          ValueRow(Strings.chargesInTotal, Strings.money((test.outOfSample ?? inSample).totalCosts)),
          if (test.dataSource == api.DataSource.SYNTHETIC) const WarningNote(Strings.syntheticWarning),
          if (test.fingerprint != null) Text(Strings.fingerprint(test.fingerprint!), style: small),
        ],
      ),
    ];
  }

  Widget _curveView(BuildContext context, api.BacktestEquityCurve curve) {
    if (curve.points.length < 2) return const Text(Strings.tooLittleData);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          curve.segment == api.BacktestEquityCurveSegmentEnum.OUT_OF_SAMPLE ? Strings.unseenParts : Strings.tunedParts,
        ),
        const SizedBox(height: 8),
        EquityChart(points: curve.points, currency: curve.currency),
        SharingNotice(curve.sharingNotice),
        if (curve.fills.isNotEmpty)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: Text(Strings.simulatedTrades(curve.fills.length, cut: curve.fillsTruncated ?? false)),
            children: [
              SizedBox(
                height: 360,
                child: ListView.builder(
                  itemCount: curve.fills.length,
                  itemBuilder: (context, index) => _fill(curve.fills[index], curve.currency),
                ),
              ),
            ],
          ),
      ],
    );
  }

  Widget _fill(api.BacktestFill fill, String currency) => ListTile(
    contentPadding: EdgeInsets.zero,
    title: InstrumentBuilder(
      backend: widget.session.backend,
      id: fill.instrumentId,
      builder: (context, instrument) => Text(
        '${Strings.side(fill.side)} ${instrument?.symbol ?? fill.instrumentId}, '
        '${Strings.fillAt(Strings.amount(fill.quantity), Strings.amount(fill.price, currency))}',
      ),
    ),
    subtitle: Text(
      [
        Strings.fillCosts(Strings.amount(fill.costs, currency)),
        Strings.humanise(fill.reason),
        Strings.moment(fill.at),
      ].join('\n'),
    ),
  );

  /// Read when asked for: a long test has thousands.
  Widget _trades() => ListenableBuilder(
    listenable: _completed,
    builder: (context, _) => _completed.value == null && _completed.failure == null && !_completed.loading
        ? _Part(
            title: Strings.completedTrades,
            children: [
              const Text(Strings.completedTradesIntro),
              Align(
                alignment: AlignmentDirectional.centerStart,
                child: OutlinedButton(onPressed: _completed.load, child: const Text(Strings.showTrades)),
              ),
            ],
          )
        : LoaderCard<api.BacktestTrades>(
            title: Strings.completedTrades,
            simulated: true,
            loader: _completed,
            builder: (context, list) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(Strings.completedTradesIntro),
                SharingNotice(list.sharingNotice),
                if (list.tradesTruncated ?? false) const WarningNote(Strings.tradesCut),
                if (list.trades.isEmpty)
                  const Text(Strings.noCompletedTrades)
                else if (list.trades.length < 4)
                  for (final trade in list.trades) _trade(trade, list.currency)
                else
                  SizedBox(
                    height: 420,
                    child: ListView.builder(
                      itemCount: list.trades.length,
                      itemBuilder: (context, index) => _trade(list.trades[index], list.currency),
                    ),
                  ),
              ],
            ),
          ),
  );

  Widget _trade(api.BacktestTrade trade, String currency) => ListTile(
    contentPadding: EdgeInsets.zero,
    title: InstrumentBuilder(
      backend: widget.session.backend,
      id: trade.instrumentId,
      builder: (context, instrument) => Text(
        '${instrument?.symbol ?? trade.instrumentId}: ${Strings.tradeReturn(trade.netReturn, trade.grossReturn)}',
      ),
    ),
    subtitle: Text(
      [
        Strings.tradePrices(
          Strings.amount(trade.quantity),
          Strings.amount(trade.entryPrice),
          Strings.amount(trade.exitPrice, currency),
        ),
        Strings.tradeSpan(trade.entryTime, trade.exitTime),
        Strings.tradeSample(trade.sample, trade.fold),
      ].join('\n'),
    ),
  );

  Widget _fold(BuildContext context, api.BacktestFold fold) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Padding(
        padding: const EdgeInsets.only(top: 8),
        child: Text(Strings.step(fold.fold), style: Theme.of(context).textTheme.titleSmall),
      ),
      ValueRow(Strings.tunedOn, Strings.range(Strings.day(fold.trainFrom), Strings.day(fold.trainTo))),
      ValueRow(Strings.judgedOn, Strings.range(Strings.day(fold.testFrom), Strings.day(fold.testTo))),
      ValueRow(
        Strings.valuesChosen,
        fold.chosenParameters.isEmpty
            ? Strings.asWritten
            : fold.chosenParameters.entries.map((e) => '${Strings.parameterName(e.key)} ${e.value}').join(', '),
      ),
      ValueRow(Strings.returnTuned, Strings.percent(fold.train.returnPct)),
      ValueRow(Strings.returnUnseen, Strings.percent(fold.test.returnPct)),
    ],
  );
}

class _Part extends StatelessWidget {
  const _Part({this.title, required this.children});

  final String? title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (title != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Text(title!, style: Theme.of(context).textTheme.titleMedium),
            ),
          ...children,
        ],
      ),
    ),
  );
}

/// The result on data the rules had not seen next to the one on data they were tuned on, so
/// neither is mistaken for the other.
class _MetricsTable extends StatelessWidget {
  const _MetricsTable({required this.inSample, required this.outOfSample});

  final api.BacktestMetrics inSample;
  final api.BacktestMetrics? outOfSample;

  static String _signed(api.Money? money) => money == null ? Strings.unknownAmount : Strings.signedMoney(money).$1;

  static final List<(String, String Function(api.BacktestMetrics))> _measures = [
    (Strings.resultAfterCosts, (m) => _signed(m.netPnl)),
    (Strings.resultBeforeCosts, (m) => _signed(m.grossPnl)),
    (Strings.costs, (m) => Strings.money(m.totalCosts)),
    (Strings.returnLabel, (m) => Strings.percent(m.returnPct)),
    (
      Strings.returnRange,
      (m) => m.returnLowPct == null || m.returnHighPct == null
          ? Strings.unknownAmount
          : Strings.range(Strings.percent(m.returnLowPct), Strings.percent(m.returnHighPct)),
    ),
    (Strings.buyAndHold, (m) => Strings.percent(m.benchmarkReturnPct)),
    (Strings.cash, (m) => Strings.percent(m.cashReturnPct)),
    (Strings.doubledCosts, (m) => _signed(m.stressedNetPnl)),
    (Strings.largestFall, (m) => Strings.percent(m.maxDrawdownPct)),
    (Strings.tradesLabel, (m) => '${m.trades}'),
    (Strings.winningTrades, (m) => Strings.percent(m.winRatePct)),
    (Strings.againstHold, (m) => Strings.percent(m.benchmarkExcessPct)),
    (Strings.costBurden, (m) => Strings.percent(m.costBurdenPct)),
    (Strings.volatility, (m) => Strings.percent(m.volatilityPct)),
    (Strings.sortino, (m) => m.sortino ?? Strings.unknownAmount),
    (Strings.profitFactor, (m) => m.profitFactor ?? Strings.unknownAmount),
    (Strings.turnover, (m) => m.turnover ?? Strings.unknownAmount),
    (Strings.shareOfVolume, (m) => Strings.percent(m.peakParticipationPct)),
    (Strings.capacity, (m) => m.capacityEstimate == null ? Strings.unknownAmount : Strings.money(m.capacityEstimate)),
  ];

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final unseen = outOfSample;
    Widget cell(String text, {bool strong = false, bool head = false}) => Padding(
      padding: const EdgeInsets.fromLTRB(8, 6, 0, 6),
      child: Text(
        text,
        textAlign: TextAlign.end,
        style: head
            ? theme.textTheme.labelMedium
            : TextStyle(
                fontWeight: strong ? FontWeight.w600 : null,
                fontFeatures: const [FontFeature.tabularFigures()],
              ),
      ),
    );
    return Table(
      columnWidths: const {0: FlexColumnWidth(1.1)},
      defaultVerticalAlignment: TableCellVerticalAlignment.middle,
      border: TableBorder(horizontalInside: BorderSide(color: theme.colorScheme.outlineVariant)),
      children: [
        TableRow(
          children: [
            const SizedBox.shrink(),
            if (unseen != null) cell(Strings.onUnseen, head: true),
            cell(unseen == null ? Strings.wholePeriod : Strings.onTuned, head: true),
          ],
        ),
        for (final (label, value) in _measures)
          TableRow(
            children: [
              Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Text(label)),
              if (unseen != null) cell(value(unseen), strong: true),
              cell(value(inSample), strong: unseen == null),
            ],
          ),
      ],
    );
  }
}
