import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/account_chooser.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';

/// What trading cost on one account. A cost that is not known is never shown as zero.
class CostsSection extends StatelessWidget {
  const CostsSection({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => AccountChooser(
    session: session,
    builder: (context, account) => _AccountCosts(session: session, account: account),
  );
}

/// The service sends a zero total when it knows no charge, so the source decides, not the figure.
bool _known(api.TcaReport report) =>
    report.costSource == api.CostSource.RECORDED || report.costSource == api.CostSource.SCHEDULE_ESTIMATE;

/// The same for a total or a group: with no order of known charges there is no rate, and its
/// zero means nothing.
bool _someKnown(int? without, String? bps) => without == 0 || bps != null;

String _bps(String? value) => value == null ? Strings.unknownAmount : Strings.bps(Strings.amount(value));

String _reasonFor(api.TcaReport report, String field) {
  final absence = report.absences.where((a) => a.field == field).firstOrNull;
  return absence == null ? Strings.unknownAmount : Strings.absence(absence.reason);
}

class _AccountCosts extends StatefulWidget {
  const _AccountCosts({required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<_AccountCosts> createState() => _AccountCostsState();
}

class _AccountCostsState extends State<_AccountCosts> {
  static const _page = 50;

  int _limit = _page;
  late final _summary = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.costSummary(widget.account.accountId)),
  );
  late final _reports = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.costReports(widget.account.accountId, limit: _limit)),
  );

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  @override
  void dispose() {
    _summary.dispose();
    _reports.dispose();
    super.dispose();
  }

  Future<void> _refresh() => Future.wait([_summary.load(), _reports.load()]);

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _refresh,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.symmetric(horizontal: 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          LoaderCard<api.TcaSummary>(
            title: Strings.whatTradingCost,
            simulated: widget.account.simulated,
            loader: _summary,
            builder: _totals,
          ),
          LoaderCard<api.TcaReportPage>(
            title: Strings.costOfEachOrder,
            simulated: widget.account.simulated,
            loader: _reports,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (page.items.isEmpty) const Text(Strings.noOrderAnalysed),
                for (final notice in {for (final r in page.items) ?r.sharingNotice}) SharingNotice(notice),
                for (final report in page.items) _tile(context, report),
                if (page.nextCursor != null && _limit < 500)
                  TextButton(
                    onPressed: _reports.loading
                        ? null
                        : () {
                            _limit += _page;
                            _reports.load();
                          },
                    child: const Text(Strings.loadMore),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 16),
        ],
      ),
    ),
  );

  Widget _totals(BuildContext context, api.TcaSummary summary) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SharingNotice(summary.sharingNotice),
        if (summary.totals.isEmpty) ...[
          const Text(Strings.noCosts, style: TextStyle(fontWeight: FontWeight.w600)),
          const Text(Strings.noCostsDetail),
        ],
        for (final total in summary.totals) ...[
          ValueRow(
            Strings.chargesIn(total.currency),
            _someKnown(total.ordersWithoutCosts, total.explicitCostBps)
                ? Strings.amount(total.explicitCosts.total, total.currency)
                : Strings.unknownAmount,
          ),
          if (total.estimatedCosts case final part? when TypedNumber.isPositive(part))
            Text(Strings.partEstimated(Strings.amount(part, total.currency)), style: theme.textTheme.bodySmall),
          if ((total.ordersWithoutCosts ?? 0) > 0) WarningNote(Strings.leftOut(total.ordersWithoutCosts!)),
          ValueRow(Strings.tradedValue, Strings.amount(total.turnover, total.currency)),
          ValueRow(Strings.chargesAgainstValue, _bps(total.explicitCostBps)),
          Text(Strings.bpsNote, style: theme.textTheme.bodySmall),
          const SizedBox(height: 8),
        ],
        if (summary.totals.length == 1 && summary.orders != null) ValueRow(Strings.ordersCounted, '${summary.orders}'),
        if (summary.feeSchedules.isNotEmpty) ...[
          const SizedBox(height: 8),
          const Text(Strings.scheduleNote, style: TextStyle(fontWeight: FontWeight.w600)),
          for (final schedule in summary.feeSchedules) _ScheduleNote(schedule),
        ],
        if (summary.cohorts.isNotEmpty) ...[
          const Divider(height: 32),
          Text(Strings.comparableGroups, style: theme.textTheme.titleSmall),
          for (final group in summary.cohorts) _group(context, group),
          Text(summary.denominatorPolicy, style: theme.textTheme.bodySmall),
        ],
        if (summary.notice != null)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Text(summary.notice!, style: theme.textTheme.bodySmall),
          ),
      ],
    );
  }

  Widget _group(BuildContext context, api.TcaCohort group) {
    final known = group.totalExplicitCosts != null && _someKnown(group.ordersWithoutCosts, group.explicitCostBps);
    return ListTile(
      contentPadding: EdgeInsets.zero,
      title: Text(group.cohort),
      subtitle: Text(
        [
          Strings.ordersInGroup(group.orders),
          '${Strings.charges}: ${known ? Strings.money(group.totalExplicitCosts) : Strings.unknownAmount}'
              '${group.explicitCostBps == null ? '' : ' (${_bps(group.explicitCostBps)})'}',
          if ((group.ordersWithoutCosts ?? 0) > 0) Strings.leftOut(group.ordersWithoutCosts!),
          if (group.averageShortfallBps != null)
            Strings.averageShortfall(_bps(group.averageShortfallBps), group.ordersWithShortfall ?? 0),
        ].join('\n'),
      ),
    );
  }

  Widget _tile(BuildContext context, api.TcaReport report) => ListTile(
    contentPadding: EdgeInsets.zero,
    onTap: () => Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => OrderCostScreen(session: widget.session, report: report),
      ),
    ),
    title: _ReportTitle(session: widget.session, report: report),
    subtitle: Text(
      [
        '${Strings.charges}: ${_known(report) ? Strings.amount(report.explicitCosts.total, report.explicitCosts.currency) : Strings.unknownAmount}',
        Strings.costSource(report.costSource),
        if (report.firstExecutedAt != null) Strings.moment(report.firstExecutedAt!),
      ].join('\n'),
    ),
    trailing: const Icon(Icons.chevron_right),
  );
}

class _ReportTitle extends StatelessWidget {
  const _ReportTitle({required this.session, required this.report, this.style});

  final SessionController session;
  final api.TcaReport report;
  final TextStyle? style;

  @override
  Widget build(BuildContext context) {
    final trade = '${Strings.side(report.side)} ${Strings.amount(report.executedQuantity)}';
    final id = report.instrumentId;
    if (id == null) return Text(trade, style: style);
    return InstrumentBuilder(
      backend: session.backend,
      id: id,
      builder: (context, instrument) => Text('$trade ${instrument?.symbol ?? id}', style: style),
    );
  }
}

class _ScheduleNote extends StatelessWidget {
  const _ScheduleNote(this.schedule);

  final api.FeeScheduleRef schedule;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Text(
      [
        '${schedule.version}: ${Strings.feeBasis(schedule.basis)}',
        schedule.description,
        ?schedule.sourceUrl,
      ].join('\n'),
      style: Theme.of(context).textTheme.bodySmall,
    ),
  );
}

/// What one order cost: the charges, and the price against the market when it was placed.
class OrderCostScreen extends StatelessWidget {
  const OrderCostScreen({super.key, required this.session, required this.report});

  final SessionController session;
  final api.TcaReport report;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    Widget title(String text) => Padding(
      padding: const EdgeInsets.only(top: 24, bottom: 4),
      child: Text(text, style: theme.textTheme.titleMedium),
    );
    return Scaffold(
      appBar: AppBar(
        title: const Text(Strings.whatOrderCost),
        actions: [EmergencyStopAction(session: session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _ReportTitle(session: session, report: report, style: theme.textTheme.titleLarge),
              if (report.simulated)
                const Padding(
                  padding: EdgeInsets.only(top: 8),
                  child: Align(alignment: AlignmentDirectional.centerStart, child: SimulatedBadge()),
                ),
              SharingNotice(report.sharingNotice),
              title(Strings.charges),
              ValueRow(Strings.chargesSource, Strings.costSource(report.costSource)),
              if (_known(report))
                ChargesView(report.explicitCosts, zeros: true)
              else
                const Text(Strings.chargesUnknown),
              if (report.feeSchedule != null) _ScheduleNote(report.feeSchedule!),
              title(Strings.againstMarket),
              Text(Strings.againstMarketDetail, style: theme.textTheme.bodySmall),
              for (final (label, field, value) in [
                (Strings.priceMoved, 'arrival_slippage', report.arrivalSlippage),
                (Strings.partNotFilled, 'opportunity_cost', report.opportunityCost),
                (Strings.totalShortfall, 'implementation_shortfall', report.implementationShortfall),
              ])
                ValueRow(label, value == null ? _reasonFor(report, field) : Strings.money(value)),
              if (report.assumptions.isNotEmpty) ...[
                title(Strings.whatWasAssumed),
                for (final assumption in report.assumptions) Text(assumption),
              ],
              const SizedBox(height: 16),
              Text(
                Strings.calculated(
                  Strings.humanise(report.coverage.toString()),
                  Strings.moment(report.calculatedAt),
                  report.modelVersion,
                ),
                style: theme.textTheme.bodySmall,
              ),
            ],
          ),
        ),
      ),
    );
  }
}
