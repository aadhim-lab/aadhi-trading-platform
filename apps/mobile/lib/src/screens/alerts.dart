import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'orders.dart';
import 'price_alerts.dart';

/// The bell in the workspace's app bar, with how many open alerts and notices about accounts
/// nobody has marked as seen, and how many watched prices were reached.
/// When the server cannot say, the bell says that instead of showing none.
class AlertsAction extends StatefulWidget {
  const AlertsAction({super.key, required this.session, required this.onOpen});

  final SessionController session;

  /// Completes when the alerts are closed again.
  final Future<void> Function() onOpen;

  @override
  State<AlertsAction> createState() => _AlertsActionState();
}

class _AlertsActionState extends State<AlertsAction> {
  late final _unseen = Loader(widget.session, () async {
    final backend = widget.session.backend;
    final counts = await Future.wait([
      backend.alerts(status: api.AlertStatus.OPEN, limit: 1).then((page) => page.unacknowledgedCount),
      backend.accountNotices(status: api.AlertStatus.OPEN, limit: 1).then((page) => page.unacknowledgedCount),
      backend.priceNotices(status: api.AlertStatus.OPEN, limit: 1).then((page) => page.unacknowledgedCount),
    ]);
    return counts.fold(0, (sum, count) => sum + count);
  });
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _unseen.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _unseen.load);
    _stopListening = widget.session.live.listen({api.StreamTopic.alerts}, _unseen.load);
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _unseen.dispose();
    super.dispose();
  }

  Future<void> _open() async {
    await widget.onOpen();
    if (mounted) await _unseen.load();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _unseen,
    builder: (context, _) {
      final unknown = _unseen.failure != null;
      final unseen = _unseen.value?.$1 ?? 0;
      return IconButton(
        tooltip: unknown ? Strings.alertsUnknown : Strings.alertsUnseen(unseen),
        onPressed: _open,
        icon: Badge(
          isLabelVisible: unknown || unseen > 0,
          label: ExcludeSemantics(child: Text(unknown ? '?' : (unseen > 99 ? '99+' : '$unseen'))),
          child: const Icon(Icons.notifications_outlined),
        ),
      );
    },
  );
}

/// What needs a person's attention: halts, orders with an unknown outcome and refusals. After
/// them, accounts that reached a loss limit, and the prices the person asked to watch.
class AlertsSection extends StatefulWidget {
  const AlertsSection({
    super.key,
    required this.session,
    required this.onOpenRisk,
    required this.onOpenBots,
    required this.onOpenPortfolio,
  });

  final SessionController session;
  final VoidCallback onOpenRisk;
  final VoidCallback onOpenBots;
  final ValueChanged<String> onOpenPortfolio;

  @override
  State<AlertsSection> createState() => _AlertsSectionState();
}

class _AlertsSectionState extends State<AlertsSection> {
  static const _page = 50;

  int _limit = _page;
  bool _all = false;
  late final _alerts = Loader(
    widget.session,
    () => widget.session.backend.alerts(status: _all ? null : api.AlertStatus.OPEN, limit: _limit),
  );
  late final _accounts = Loader(
    widget.session,
    () => widget.session.backend.accountNotices(status: _all ? null : api.AlertStatus.OPEN),
  );

  /// The notices do not name the account. Without the names its ID is shown.
  late final _names = Loader(
    widget.session,
    () async => {for (final a in await widget.session.backend.allAccounts()) a.accountId: a.name},
  );
  late final _prices = Loader(
    widget.session,
    () => widget.session.backend.priceNotices(status: _all ? null : api.AlertStatus.OPEN),
  );
  late final _seen = Submission(widget.session);
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _names.load();
    _load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _load);
    _stopListening = widget.session.live.listen({api.StreamTopic.alerts}, _load);
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _seen.dispose();
    _alerts.dispose();
    _accounts.dispose();
    _names.dispose();
    _prices.dispose();
    super.dispose();
  }

  Future<void> _load() => Future.wait([_alerts.load(), _accounts.load(), _prices.load()]);

  Future<void> _acknowledge(String alertId) async {
    await _seen.send(alertId, (key) => widget.session.backend.acknowledgeAlert(alertId, key: key));
    if (mounted) await _alerts.load();
  }

  Future<void> _acknowledgeAccount(String noticeId) async {
    await _seen.send(noticeId, (key) => widget.session.backend.acknowledgeAccountNotice(noticeId, key: key));
    if (mounted) await _accounts.load();
  }

  Future<void> _acknowledgePrice(String noticeId) async {
    await _seen.send(noticeId, (key) => widget.session.backend.acknowledgePriceNotice(noticeId, key: key));
    if (mounted) await _prices.load();
  }

  void _show({required bool all}) {
    setState(() => _all = all);
    _limit = _page;
    _load();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.alertsIntro),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              ChoiceChip(label: const Text(Strings.alertsOpen), selected: !_all, onSelected: (_) => _show(all: false)),
              ChoiceChip(label: const Text(Strings.alertsAll), selected: _all, onSelected: (_) => _show(all: true)),
            ],
          ),
          ListenableBuilder(
            listenable: _seen,
            builder: (context, _) =>
                _seen.failure == null ? const SizedBox.shrink() : FailureView(failure: _seen.failure!, compact: true),
          ),
          LoaderCard<api.AlertPage>(
            title: Strings.alerts,
            loader: _alerts,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (page.items.isEmpty)
                  Text(
                    _all ? Strings.noAlertsAtAll : Strings.noOpenAlerts,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                for (final alert in page.items) _alert(context, alert),
                if (page.nextCursor != null && _limit < 200)
                  TextButton(
                    onPressed: _alerts.loading
                        ? null
                        : () {
                            _limit += _page;
                            _alerts.load();
                          },
                    child: const Text(Strings.loadMore),
                  ),
              ],
            ),
          ),
          LoaderCard<api.AccountNoticePage>(
            title: Strings.accounts,
            loader: _accounts,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (page.items.isEmpty) Text(_all ? Strings.noAccountNotices : Strings.noOpenAccountNotices),
                for (final notice in page.items) _account(context, notice),
                if (page.nextCursor != null) const Text(Strings.moreAccountNotices),
              ],
            ),
          ),
          LoaderCard<api.PriceNoticePage>(
            title: Strings.pricesReached,
            loader: _prices,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (page.items.isEmpty) Text(_all ? Strings.noPriceReached : Strings.noNewPriceReached),
                for (final notice in page.items) _price(context, notice),
                Align(
                  alignment: AlignmentDirectional.centerStart,
                  child: TextButton(
                    onPressed: () =>
                        Navigator.of(context)
                            .push(MaterialPageRoute<void>(builder: (_) => PriceAlertsScreen(session: widget.session))),
                    child: const Text(Strings.seePriceAlerts),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    ),
  );

  /// In the server's words, whatever kind it is. Seen is not over: it stays open until the
  /// account is back inside its limit.
  Widget _account(BuildContext context, api.AccountNotice notice) {
    final small = Theme.of(context).textTheme.bodySmall;
    final open = notice.status == api.AlertStatus.OPEN;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(notice.title, style: Theme.of(context).textTheme.titleSmall),
          const SizedBox(height: 4),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              StatusChip(
                open ? Strings.warning : Strings.alertOver,
                color: open ? SemanticColors.of(context).warning : Theme.of(context).colorScheme.outline,
              ),
              if (notice.simulated) const SimulatedBadge(),
            ],
          ),
          const SizedBox(height: 4),
          ListenableBuilder(
            listenable: _names,
            builder: (context, _) => Text(
              _names.value?.$1[notice.accountId] ?? notice.accountId,
              style: const TextStyle(fontWeight: FontWeight.w600),
            ),
          ),
          Text(notice.detail),
          Text(Strings.moment(notice.firstAt), style: small),
          if (notice.resolvedAt != null) Text(Strings.alertEnded(notice.resolvedAt!), style: small),
          if (notice.acknowledgedAt != null) Text(Strings.alertSeen(notice.acknowledgedAt!), style: small),
          Wrap(
            spacing: 8,
            children: [
              switch (notice.kind) {
                'BOT_STOPPED' => TextButton(onPressed: widget.onOpenBots, child: const Text(Strings.seeBots)),
                // Closing a position frees its margin, so the way leads to what the account holds.
                'MARGIN_SHORT' => TextButton(
                  onPressed: () => widget.onOpenPortfolio(notice.accountId),
                  child: const Text(Strings.seePositions),
                ),
                _ => TextButton(onPressed: widget.onOpenRisk, child: const Text(Strings.seeRisk)),
              },
              if (open && notice.acknowledgedAt == null) _markSeen(() => _acknowledgeAccount(notice.noticeId)),
            ],
          ),
        ],
      ),
    );
  }

  Widget _price(BuildContext context, api.PriceNotice notice) {
    final small = Theme.of(context).textTheme.bodySmall;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(notice.title, style: Theme.of(context).textTheme.titleSmall),
          if (notice.simulated) ...[const SizedBox(height: 4), const SimulatedBadge()],
          const SizedBox(height: 4),
          Text(notice.detail),
          Text(_when(notice.occurrences, notice.firstAt, notice.lastAt), style: small),
          if (notice.acknowledgedAt != null)
            Text(Strings.alertSeen(notice.acknowledgedAt!), style: small)
          else
            _markSeen(() => _acknowledgePrice(notice.noticeId)),
        ],
      ),
    );
  }

  static String _when(int times, DateTime first, DateTime last) =>
      times > 1 ? Strings.alertRepeated(times, first, last) : Strings.moment(first);

  Widget _markSeen(VoidCallback mark) => ListenableBuilder(
    listenable: _seen,
    builder: (context, _) => TextButton(onPressed: _seen.busy ? null : mark, child: const Text(Strings.markSeen)),
  );

  Widget _alert(BuildContext context, api.Alert alert) {
    final colors = SemanticColors.of(context);
    final small = Theme.of(context).textTheme.bodySmall;
    final open = alert.status == api.AlertStatus.OPEN;
    final critical = alert.severity == api.AlertSeverity.CRITICAL;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(alert.title, style: Theme.of(context).textTheme.titleSmall),
          const SizedBox(height: 4),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              StatusChip(
                open ? (critical ? Strings.critical : Strings.warning) : Strings.alertOver,
                color: open ? (critical ? colors.negative : colors.warning) : Theme.of(context).colorScheme.outline,
              ),
              if (alert.simulated) const SimulatedBadge(),
            ],
          ),
          const SizedBox(height: 4),
          Text(alert.detail),
          Text(_when(alert.occurrences, alert.firstAt, alert.lastAt), style: small),
          if (alert.resolvedAt != null) Text(Strings.alertEnded(alert.resolvedAt!), style: small),
          if (alert.acknowledgedAt != null) Text(Strings.alertSeen(alert.acknowledgedAt!), style: small),
          Wrap(
            spacing: 8,
            children: [
              if (alert.subjectType == api.AlertSubjectTypeEnum.ORDER)
                TextButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => OrderScreen(session: widget.session, orderId: alert.subjectId),
                    ),
                  ),
                  child: const Text(Strings.seeTheOrder),
                )
              else
                TextButton(onPressed: widget.onOpenRisk, child: const Text(Strings.seeRisk)),
              if (open && alert.acknowledgedAt == null) _markSeen(() => _acknowledge(alert.alertId)),
            ],
          ),
        ],
      ),
    );
  }
}
