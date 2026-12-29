import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'emergency_stop.dart';

/// What the imported trades of an account show, as the ledger works it out (ADR 0084).
///
/// It describes and does not advise: no wording here says what to do, gives a score or names a
/// cause. The phone adds nothing up.
class TradeCheckupScreen extends StatefulWidget {
  const TradeCheckupScreen({super.key, required this.session, required this.accountId});

  final SessionController session;
  final String accountId;

  @override
  State<TradeCheckupScreen> createState() => _TradeCheckupScreenState();
}

class _TradeCheckupScreenState extends State<TradeCheckupScreen> {
  int _days = 0;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.checkup),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
            child: DropdownButtonFormField<int>(
              initialValue: _days,
              isExpanded: true,
              decoration: const InputDecoration(labelText: Strings.period, border: OutlineInputBorder(), isDense: true),
              items: [
                for (final MapEntry(key: days, value: label) in Strings.checkupPeriods.entries)
                  DropdownMenuItem(value: days, child: Text(label)),
              ],
              onChanged: (days) => setState(() => _days = days ?? 0),
            ),
          ),
          // Each period has its own answer, so that figures of one never stand under the name of another.
          Expanded(
            child: _Report(key: ValueKey(_days), session: widget.session, accountId: widget.accountId, days: _days),
          ),
        ],
      ),
    ),
  );
}

class _Report extends StatefulWidget {
  const _Report({super.key, required this.session, required this.accountId, required this.days});

  final SessionController session;
  final String accountId;

  /// How many days back; zero for everything.
  final int days;

  @override
  State<_Report> createState() => _ReportState();
}

class _ReportState extends State<_Report> {
  final Map<String, String> _symbols = {};
  late final _checkup = Loader(widget.session, _read);

  @override
  void initState() {
    super.initState();
    _checkup.load();
  }

  @override
  void dispose() {
    _checkup.dispose();
    super.dispose();
  }

  Future<api.TradeCheckup?> _read() async {
    final backend = widget.session.backend;
    final from = widget.days == 0 ? null : DateTime.now().subtract(Duration(days: widget.days));
    final checkup = await widget.session.forAccount(() => backend.tradeCheckup(widget.accountId, from: from));
    final unknown = {
      for (final results in checkup?.results ?? const <api.CheckupResults>[])
        for (final traded in results.instruments) traded.instrumentId,
    }.difference(_symbols.keys.toSet());
    // A failed lookup leaves the ID.
    await Future.wait([
      for (final id in unknown)
        backend
            .instrument(id)
            .then((i) => _symbols[id] = i.symbol)
            .catchError((Object _) => id, test: (e) => e is ApiFailure),
    ]);
    return checkup;
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _checkup,
    builder: (context, _) {
      final value = _checkup.value;
      final failure = _checkup.failure;
      if (value == null && failure == null) return const Center(child: CircularProgressIndicator());
      final data = value?.$1;
      return RefreshIndicator(
        onRefresh: _checkup.load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: [
            if (_checkup.loading) const LinearProgressIndicator(minHeight: 2),
            if (failure != null) FailureView(failure: failure, onRetry: _checkup.load, compact: value != null),
            if (value != null && data == null) const Text(Strings.checkupUnavailable),
            if (data != null) ..._found(context, data),
          ],
        ),
      );
    },
  );

  List<Widget> _found(BuildContext context, api.TradeCheckup data) {
    if (data.orders == 0 && data.results.isEmpty) {
      return widget.days == 0
          ? const [Text(Strings.checkupNoTrades), Text(Strings.checkupNoTradesDetail)]
          : const [Text(Strings.checkupNothingInPeriod), Text(Strings.checkupLongerPeriod)];
    }
    final (first, last) = (data.firstTradeAt, data.lastTradeAt);
    return [
      Row(
        children: [
          Expanded(child: Text(Strings.checkupOrders(data.orders, first, last))),
          if (data.simulated) const SimulatedBadge(),
        ],
      ),
      SharingNotice(data.sharingNotice),
      if (data.results.isEmpty)
        const _Part(title: Strings.noClosedTrade, children: [Text(Strings.noClosedTradeDetail)]),
      for (final results in data.results) ..._currency(context, results, data.minimumCases),
      _leftOut(data.leftOut),
      _method(context, data),
    ];
  }

  List<Widget> _currency(BuildContext context, api.CheckupResults results, int minimum) {
    final small = Theme.of(context).textTheme.bodySmall;
    final after = results.basis == api.CheckupBasis.AFTER_CHARGES;
    final turned = results.turnedByCharges ?? 0;
    final charges = results.charges;
    final soon = results.openedSoonAfterLoss;
    final held = results.holding.where((group) => group.trades > 0);
    api.Money money(String amount) => api.Money(amount: amount, currency: results.currency);
    Widget signed(String? amount) => amount == null ? const Text(Strings.checkupNone) : _Signed(money(amount));
    return [
      _Part(
        title: Strings.resultsIn(results.currency),
        children: [
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: StatusChip(
              after ? Strings.afterCharges : Strings.beforeCharges,
              color: after ? Theme.of(context).colorScheme.outline : SemanticColors.of(context).warning,
            ),
          ),
          _Row(Strings.result, figure: _Signed(money(results.result))),
          if (!after) Text(Strings.chargesNotTakenOff, style: small),
          _Row(Strings.beforeCharges, figure: _Signed(money(results.resultBeforeCharges))),
          _Row(
            Strings.charges,
            figure: Text(charges == null ? Strings.chargesNotKnown : Strings.money(money(charges))),
          ),
          if (charges != null) Text(Strings.chargesEstimate, style: small),
          _Row(
            Strings.closedTrades,
            detail: Strings.gainedAndLost(results.gains, results.losses),
            figure: Text('${results.trades}'),
          ),
          if (turned > 0) Text(Strings.turnedByCharges(turned)),
        ],
      ),
      _Part(
        title: Strings.sideBySide,
        children: [
          _SideBySide(
            heads: const (Strings.gains, Strings.losses),
            rows: [
              (Strings.tradesHead, Text('${results.gains}'), Text('${results.losses}')),
              (Strings.average, signed(results.averageGain), signed(results.averageLoss)),
              (Strings.largest, signed(results.largestGain), signed(results.largestLoss)),
              (
                Strings.typicalTimeHeld,
                Text(Strings.held(results.medianSecondsHeldGains)),
                Text(Strings.held(results.medianSecondsHeldLosses)),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(Strings.typicalMeans, style: small),
        ],
      ),
      if (held.isNotEmpty)
        _Part(
          title: Strings.byTimeHeld,
          children: [
            for (final group in held)
              _Row(
                Strings.checkupGroup(group.group),
                detail: Strings.tradesGained(group.trades, group.gains),
                figure: _Signed(money(group.result)),
              ),
          ],
        ),
      _Part(
        title: Strings.afterLossAndGain,
        children: [
          _SideBySide(
            heads: const (Strings.afterLoss, Strings.afterGain),
            rows: [
              for (final c in results.comparisons)
                (
                  Strings.checkupHabit(c.habit),
                  _side(context, c.unit, c.afterLoss, results.currency),
                  _side(context, c.unit, c.afterGain, results.currency),
                ),
            ],
          ),
          const SizedBox(height: 8),
          if (soon != null && soon.trades > 0)
            Text(Strings.openedSoonAfterLoss(soon.trades, soon.gains, Strings.signedMoney(money(soon.result)).$1)),
          Text(Strings.casesNeeded(minimum), style: small),
        ],
      ),
      if (results.instruments.isNotEmpty)
        _Part(
          title: Strings.largestResults,
          children: [
            for (final traded in results.instruments)
              _Row(
                _symbols[traded.instrumentId] ?? traded.instrumentId,
                detail: Strings.tradesGained(traded.trades, traded.gains),
                figure: _Signed(money(traded.result)),
              ),
            if (results.instrumentsTraded > results.instruments.length)
              Text(Strings.largestOf(results.instruments.length, results.instrumentsTraded), style: small),
          ],
        ),
    ];
  }

  Widget _side(BuildContext context, api.CheckupUnit unit, api.CheckupSide side, String currency) => Column(
    crossAxisAlignment: CrossAxisAlignment.end,
    children: [
      Text(
        side.value == null ? Strings.tooFew : Strings.checkupFigure(unit, side.value!, currency),
        textAlign: TextAlign.end,
      ),
      Text(Strings.cases(side.cases), textAlign: TextAlign.end, style: Theme.of(context).textTheme.bodySmall),
    ],
  );

  Widget _leftOut(api.CheckupLeftOut left) {
    final lines = [
      if (left.salesWithoutPurchase > 0) Strings.salesWithoutPurchase(left.salesWithoutPurchase),
      if (left.endedContracts > 0) Strings.endedContracts(left.endedContracts),
      if (left.openPositions > 0) Strings.stillHeld(left.openPositions),
      if (left.ordersWithoutTime > 0) Strings.ordersWithoutTime(left.ordersWithoutTime),
    ];
    if (lines.isEmpty) return const SizedBox.shrink();
    return _Part(title: Strings.notCounted, children: [for (final line in lines) _Point(line)]);
  }

  Widget _method(BuildContext context, api.TradeCheckup data) => _Part(
    title: Strings.howWorkedOut,
    children: [
      for (final line in data.method) _Point(line),
      for (final schedule in data.feeSchedules)
        _Point(Strings.ratesUsed(schedule.version, Strings.feeBasis(schedule.basis))),
      const SizedBox(height: 8),
      Text(data.notice, style: const TextStyle(fontWeight: FontWeight.w600)),
    ],
  );
}

class _Part extends StatelessWidget {
  const _Part({required this.title, required this.children});

  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Semantics(header: true, child: Text(title, style: Theme.of(context).textTheme.titleMedium)),
          const SizedBox(height: 8),
          ...children,
        ],
      ),
    ),
  );
}

/// An amount with its sign. The colour only repeats the sign.
class _Signed extends StatelessWidget {
  const _Signed(this.money);

  final api.Money money;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final (text, direction) = Strings.signedMoney(money);
    return Text(
      text,
      textAlign: TextAlign.end,
      style: TextStyle(color: direction > 0 ? colors.positive : (direction < 0 ? colors.negative : null)),
    );
  }
}

class _Row extends StatelessWidget {
  const _Row(this.label, {required this.figure, this.detail});

  final String label;
  final String? detail;
  final Widget figure;

  @override
  Widget build(BuildContext context) => MergeSemantics(
    child: Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(label),
                if (detail != null) Text(detail!, style: Theme.of(context).textTheme.bodySmall),
              ],
            ),
          ),
          const SizedBox(width: 12),
          Flexible(child: figure),
        ],
      ),
    ),
  );
}

/// Two sides of one question.
class _SideBySide extends StatelessWidget {
  const _SideBySide({required this.heads, required this.rows});

  final (String, String) heads;
  final List<(String, Widget, Widget)> rows;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    Widget cell(Widget child) => Padding(
      padding: const EdgeInsets.fromLTRB(8, 8, 0, 8),
      child: Align(alignment: AlignmentDirectional.centerEnd, child: child),
    );
    Widget head(String text) => cell(Text(text, textAlign: TextAlign.end, style: theme.textTheme.labelMedium));
    return Table(
      columnWidths: const {0: FlexColumnWidth(1.2)},
      defaultVerticalAlignment: TableCellVerticalAlignment.middle,
      border: TableBorder(horizontalInside: BorderSide(color: theme.colorScheme.outlineVariant)),
      children: [
        TableRow(children: [const SizedBox.shrink(), head(heads.$1), head(heads.$2)]),
        for (final (label, one, other) in rows)
          TableRow(
            children: [
              Padding(padding: const EdgeInsets.symmetric(vertical: 8), child: Text(label)),
              cell(one),
              cell(other),
            ],
          ),
      ],
    );
  }
}

class _Point extends StatelessWidget {
  const _Point(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const ExcludeSemantics(child: Text('\u2022')),
        const SizedBox(width: 8),
        Expanded(child: Text(text)),
      ],
    ),
  );
}
