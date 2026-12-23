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

/// The bell in the workspace's app bar, with how many open alerts nobody has marked as seen.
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
  late final _alerts = Loader(
    widget.session,
    () => widget.session.backend.alerts(status: api.AlertStatus.OPEN, limit: 1),
  );
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _alerts.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _alerts.load);
    _stopListening = widget.session.live.listen({api.StreamTopic.alerts}, _alerts.load);
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _alerts.dispose();
    super.dispose();
  }

  Future<void> _open() async {
    await widget.onOpen();
    if (mounted) await _alerts.load();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _alerts,
    builder: (context, _) {
      final unknown = _alerts.failure != null;
      final unseen = _alerts.value?.$1.unacknowledgedCount ?? 0;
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

/// What needs a person's attention: halts, orders with an unknown outcome, and refusals.
class AlertsSection extends StatefulWidget {
  const AlertsSection({super.key, required this.session, required this.onOpenRisk});

  final SessionController session;
  final VoidCallback onOpenRisk;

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
  late final _seen = Submission(widget.session);
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _alerts.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _alerts.load);
    _stopListening = widget.session.live.listen({api.StreamTopic.alerts}, _alerts.load);
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _seen.dispose();
    _alerts.dispose();
    super.dispose();
  }

  Future<void> _acknowledge(String alertId) async {
    await _seen.send(alertId, (key) => widget.session.backend.acknowledgeAlert(alertId, key: key));
    if (mounted) await _alerts.load();
  }

  void _show({required bool all}) {
    setState(() => _all = all);
    _limit = _page;
    _alerts.load();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _alerts.load,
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
        ],
      ),
    ),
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
          Text(
            alert.occurrences > 1
                ? Strings.alertRepeated(alert.occurrences, alert.firstAt, alert.lastAt)
                : Strings.moment(alert.firstAt),
            style: small,
          ),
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
              if (open && alert.acknowledgedAt == null)
                ListenableBuilder(
                  listenable: _seen,
                  builder: (context, _) => TextButton(
                    onPressed: _seen.busy ? null : () => _acknowledge(alert.alertId),
                    child: const Text(Strings.markSeen),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }
}
