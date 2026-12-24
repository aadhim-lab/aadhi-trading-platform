import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/day_row.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'emergency_stop.dart';

/// The person's own price alerts. The server watches the prices; the app only shows them.
class PriceAlertsScreen extends StatefulWidget {
  const PriceAlertsScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<PriceAlertsScreen> createState() => _PriceAlertsScreenState();
}

class _PriceAlertsScreenState extends State<PriceAlertsScreen> {
  static const _page = 50;

  int _limit = _page;
  late final _alerts = Loader(widget.session, () => widget.session.backend.priceAlerts(limit: _limit));
  late final _change = Submission(widget.session);
  late final ForegroundTimer _timer;

  @override
  void initState() {
    super.initState();
    _alerts.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _alerts.load);
  }

  @override
  void dispose() {
    _timer.dispose();
    _change.dispose();
    _alerts.dispose();
    super.dispose();
  }

  Future<void> _send(api.PriceAlert alert, {required bool rearm}) async {
    final backend = widget.session.backend;
    final id = alert.priceAlertId;
    await _change.send<Object>(
      (id, rearm),
      (key) async => rearm ? await backend.rearmPriceAlert(id, key: key) : await backend.deletePriceAlert(id, key: key),
    );
    if (mounted) await _alerts.load();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.priceAlerts),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: RefreshIndicator(
        onRefresh: _alerts.load,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: ListenableBuilder(
            listenable: _change,
            builder: (context, _) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(Strings.priceAlertsIntro),
                if (_change.failure != null) FailureView(failure: _change.failure!, compact: true),
                LoaderCard<api.PriceAlertPage>(
                  title: Strings.priceAlerts,
                  loader: _alerts,
                  builder: (context, page) => Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (page.items.isEmpty) ...[
                        const Text(Strings.noPriceAlerts, style: TextStyle(fontWeight: FontWeight.w600)),
                        const Text(Strings.noPriceAlertsDetail),
                      ],
                      for (final notice in {for (final alert in page.items) ?alert.sharingNotice})
                        SharingNotice(notice),
                      for (final alert in page.items) _alert(context, alert),
                      if (page.nextCursor != null && _limit < 500)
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
        ),
      ),
    ),
  );

  Widget _alert(BuildContext context, api.PriceAlert alert) {
    final colors = SemanticColors.of(context);
    final small = Theme.of(context).textTheme.bodySmall;
    final active = alert.status == api.PriceAlertStatus.ACTIVE;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text('${alert.symbol} · ${alert.venue}', style: Theme.of(context).textTheme.titleSmall),
          Text(Strings.priceAlertRule(alert.condition, Strings.amount(alert.price, alert.currency))),
          const SizedBox(height: 4),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              StatusChip(
                Strings.priceAlertStatus(alert.status),
                color: switch (alert.status) {
                  api.PriceAlertStatus.ACTIVE => colors.positive,
                  api.PriceAlertStatus.TRIGGERED => colors.warning,
                  api.PriceAlertStatus.EXPIRED => Theme.of(context).colorScheme.outline,
                },
              ),
              if (alert.simulated) const SimulatedBadge(),
            ],
          ),
          if (alert.note != null) Text(alert.note!),
          if (alert.triggeredAt != null)
            Text(
              Strings.reachedAt(alert.triggeredAt!, Strings.amount(alert.triggeredPrice, alert.currency)),
              style: small,
            ),
          if (alert.expiresAt != null) Text('${Strings.until} ${Strings.moment(alert.expiresAt!)}', style: small),
          Wrap(
            children: [
              if (!active)
                TextButton(
                  onPressed: _change.busy ? null : () => _send(alert, rearm: true),
                  child: const Text(Strings.watchAgain),
                ),
              TextButton(
                onPressed: _change.busy ? null : () => _send(alert, rearm: false),
                child: const Text(Strings.delete),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

/// Sets an alert on one instrument. Closes with the alert.
class PriceAlertFormScreen extends StatefulWidget {
  const PriceAlertFormScreen({super.key, required this.session, required this.instrument});

  final SessionController session;
  final api.Instrument instrument;

  @override
  State<PriceAlertFormScreen> createState() => _PriceAlertFormScreenState();
}

class _PriceAlertFormScreenState extends State<PriceAlertFormScreen> {
  final _price = TextEditingController();
  final _note = TextEditingController();
  late final _submission = Submission(widget.session);
  api.PriceAlertCondition _condition = api.PriceAlertCondition.ABOVE;
  DateTime? _until;

  @override
  void dispose() {
    _price.dispose();
    _note.dispose();
    _submission.dispose();
    super.dispose();
  }

  String? get _problem {
    final price = TypedNumber.clean(_price.text);
    if (!TypedNumber.isPositive(price)) return Strings.aboveZero;
    final tick = widget.instrument.tickSize;
    return TypedNumber.isMultipleOf(price, tick) ? null : Strings.onTheTick(tick);
  }

  Future<void> _save() async {
    final price = TypedNumber.clean(_price.text);
    final note = _note.text.trim();
    final alert = api.PriceAlertInput(
      instrumentId: widget.instrument.instrumentId,
      condition: _condition,
      price: price,
      note: note.isEmpty ? null : note,
      // The chosen day still counts.
      expiresAt: _until?.add(const Duration(days: 1)).subtract(const Duration(seconds: 1)),
    );
    final made = await _submission.send((
      _condition,
      price,
      note,
      _until,
    ), (key) => widget.session.backend.createPriceAlert(alert, key: key));
    if (mounted && made != null) Navigator.of(context).pop(made);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.newPriceAlert),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _price]),
        builder: (context, _) {
          final busy = _submission.busy;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(widget.instrument.symbol, style: Theme.of(context).textTheme.titleLarge),
                const Text(Strings.priceAlertsIntro),
                const SizedBox(height: 16),
                SegmentedButton<api.PriceAlertCondition>(
                  segments: const [
                    ButtonSegment(value: api.PriceAlertCondition.ABOVE, label: Text(Strings.risesTo)),
                    ButtonSegment(value: api.PriceAlertCondition.BELOW, label: Text(Strings.fallsTo)),
                  ],
                  selected: {_condition},
                  onSelectionChanged: busy ? null : (chosen) => setState(() => _condition = chosen.single),
                ),
                const SizedBox(height: 16),
                TextField(
                  controller: _price,
                  enabled: !busy,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: InputDecoration(
                    labelText: '${Strings.alertPrice} (${widget.instrument.quoteCurrency})',
                    errorText: _price.text.isEmpty ? null : _problem,
                    border: const OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 16),
                TextField(
                  controller: _note,
                  enabled: !busy,
                  maxLength: 140,
                  decoration: const InputDecoration(labelText: Strings.noteToSelf, border: OutlineInputBorder()),
                ),
                DayRow(
                  Strings.watchUntil,
                  _until,
                  busy ? null : (day) => setState(() => _until = day),
                  clearable: true,
                  firstDay: DayRow.today(),
                  lastDay: DayRow.today().add(const Duration(days: 364)),
                ),
                if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: busy || _problem != null ? null : _save,
                  child: const Text(Strings.setPriceAlert),
                ),
                if (busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );
}
