import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/day_row.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'emergency_stop.dart';

/// One conversion rate, where it comes from and from when it applies.
///
/// It is never market data, and it must not read as if it were confirmed.
class FxRateView extends StatelessWidget {
  const FxRateView({
    super.key,
    required this.from,
    required this.to,
    required this.rate,
    required this.asOf,
    this.origin,
    this.stale = false,
  });

  final String from;
  final String to;
  final String rate;
  final DateTime asOf;
  final api.FxRateOrigin? origin;
  final bool stale;

  @override
  Widget build(BuildContext context) {
    final warning = Theme.of(context).colorScheme.error;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(Strings.fxRate(from, rate, to), style: const TextStyle(fontWeight: FontWeight.w600)),
          if (origin != null) Text(Strings.fxOrigin(origin!)),
          if (stale) StatusChip(Strings.fxOutOfDate, color: warning),
          Text(Strings.fxFrom(Strings.moment(asOf)), style: Theme.of(context).textTheme.bodySmall),
        ],
      ),
    );
  }
}

/// The rates that value an account in its own currency. Shown only for an account that needs one.
class FxRatesCard extends StatelessWidget {
  const FxRatesCard({super.key, required this.session, required this.portfolio, required this.onRecorded});

  final SessionController session;
  final api.Portfolio portfolio;
  final VoidCallback onRecorded;

  static const _missing = 'fx:';

  /// True for a gap that this card explains, so that the totals need not.
  static bool explains(api.Absence absence) => absence.field.startsWith(_missing);

  Set<String> get _withoutRate => {
    for (final a in portfolio.absences)
      if (explains(a)) a.field.substring(_missing.length),
  };

  @override
  Widget build(BuildContext context) {
    final base = portfolio.baseCurrency;
    final missing = _withoutRate.toList()..sort();
    final others = {
      for (final rate in portfolio.fxRates) rate.fromCurrency,
      for (final money in portfolio.cash) money.currency,
    }.difference({base, ...missing}).toList()..sort();
    final currencies = [...missing, ...others];
    if (currencies.isEmpty) return const SizedBox.shrink();
    return Card(
      margin: const EdgeInsets.only(top: 16),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(Strings.currencyConversion, style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            const Text(Strings.fxIntro),
            if (missing.isNotEmpty) WarningNote(Strings.fxMissing(missing.join(', '), base)),
            for (final rate in portfolio.fxRates)
              FxRateView(
                from: rate.fromCurrency,
                to: rate.toCurrency,
                rate: rate.rate,
                asOf: rate.asOf,
                origin: rate.origin,
                stale: rate.stale,
              ),
            Wrap(
              spacing: 8,
              children: [
                OutlinedButton(
                  onPressed: () async {
                    final made = await FxRateFormScreen.open(
                      context,
                      session: session,
                      accountId: portfolio.accountId,
                      currencies: currencies,
                      base: base,
                    );
                    if (made != null) onRecorded();
                  },
                  child: const Text(Strings.enterRate),
                ),
                TextButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => _FxHistoryScreen(session: session, accountId: portfolio.accountId),
                    ),
                  ),
                  child: const Text(Strings.everyRate),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

/// Every rate entered for one account, newest first.
class _FxHistoryScreen extends StatefulWidget {
  const _FxHistoryScreen({required this.session, required this.accountId});

  final SessionController session;
  final String accountId;

  @override
  State<_FxHistoryScreen> createState() => _FxHistoryScreenState();
}

class _FxHistoryScreenState extends State<_FxHistoryScreen> {
  static const _shown = 100;

  late final _rates = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.fxRates(widget.accountId, limit: _shown)),
  );

  @override
  void initState() {
    super.initState();
    _rates.load();
  }

  @override
  void dispose() {
    _rates.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.currencyConversion),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: LoaderCard<api.FxRatePage>(
          title: Strings.everyRate,
          loader: _rates,
          builder: (context, page) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (page.items.isEmpty) const Text(Strings.noRates),
              for (final rate in page.items)
                FxRateView(
                  from: rate.fromCurrency,
                  to: rate.toCurrency,
                  rate: rate.rate,
                  asOf: rate.asOf,
                  origin: rate.origin,
                ),
              if (page.nextCursor != null) const Text(Strings.onlyNewestRates),
            ],
          ),
        ),
      ),
    ),
  );
}

/// Enters the rate a person knows from their own source. The phone converts nothing with it.
class FxRateFormScreen extends StatefulWidget {
  const FxRateFormScreen({
    super.key,
    required this.session,
    required this.accountId,
    required this.currencies,
    required this.base,
  });

  final SessionController session;
  final String accountId;

  /// The currencies that can be converted from. The first is chosen.
  final List<String> currencies;

  /// The account's own currency.
  final String base;

  /// The ledger calls a rate out of date after this long (`SettlementCurrency.rate_stale`).
  static const _outOfDateAfter = Duration(days: 4);

  static bool tooOldForIdeas(api.FxRate rate) => DateTime.now().difference(rate.asOf) > _outOfDateAfter;

  /// The rate that was saved, or null when none was.
  static Future<api.FxRate?> open(
    BuildContext context, {
    required SessionController session,
    required String accountId,
    required List<String> currencies,
    required String base,
  }) => Navigator.of(context).push(
    MaterialPageRoute<api.FxRate>(
      builder: (_) => FxRateFormScreen(session: session, accountId: accountId, currencies: currencies, base: base),
    ),
  );

  @override
  State<FxRateFormScreen> createState() => _FxRateFormScreenState();
}

class _FxRateFormScreenState extends State<FxRateFormScreen> {
  final _rate = TextEditingController();
  late final _submission = Submission(widget.session);
  late String _from = widget.currencies.first;

  /// Whole minutes, as the pickers give them, so that the same time can be chosen to correct a rate.
  DateTime _asOf = _thisMinute();
  api.FxRateOrigin _origin = api.FxRateOrigin.USER_PROVIDED;

  static DateTime _thisMinute() {
    final now = DateTime.now().toUtc();
    return DateTime.utc(now.year, now.month, now.day, now.hour, now.minute);
  }

  @override
  void dispose() {
    _rate.dispose();
    _submission.dispose();
    super.dispose();
  }

  /// A comma is refused, not dropped: "83,25" must never be saved as 8325.
  bool get _comma => _rate.text.contains(',');

  String get _typed => _rate.text.trim();

  bool get _ahead => _asOf.isAfter(DateTime.now());

  Future<void> _pickTime() async {
    final picked = await showTimePicker(
      context: context,
      initialTime: TimeOfDay(hour: _asOf.hour, minute: _asOf.minute),
      builder: (context, child) =>
          MediaQuery(data: MediaQuery.of(context).copyWith(alwaysUse24HourFormat: true), child: child!),
    );
    if (!mounted || picked == null) return;
    setState(() => _asOf = DateTime.utc(_asOf.year, _asOf.month, _asOf.day, picked.hour, picked.minute));
  }

  Future<void> _save() async {
    final draft = api.FxRateDraft(fromCurrency: _from, rate: _typed, asOf: _asOf, origin: _origin);
    final made = await _submission.send((
      _from,
      _typed,
      _asOf,
      _origin,
    ), (key) => widget.session.backend.recordFxRate(widget.accountId, draft, key: key));
    if (mounted && made != null) Navigator.of(context).pop(made);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.enterRate),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _rate]),
        builder: (context, _) {
          final busy = _submission.busy;
          final valid = TypedNumber.isPositive(_typed);
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(Strings.fxIntro),
                const SizedBox(height: 16),
                if (widget.currencies.length > 1) ...[
                  DropdownButtonFormField<String>(
                    initialValue: _from,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: Strings.currency, border: OutlineInputBorder()),
                    items: [for (final c in widget.currencies) DropdownMenuItem(value: c, child: Text(c))],
                    onChanged: busy ? null : (c) => setState(() => _from = c ?? _from),
                  ),
                  const SizedBox(height: 16),
                ],
                TextField(
                  controller: _rate,
                  enabled: !busy,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: InputDecoration(
                    labelText: Strings.unitsFor(widget.base, _from),
                    errorText: _rate.text.isEmpty || valid
                        ? null
                        : _comma
                        ? Strings.decimalPoint
                        : Strings.aboveZero,
                    border: const OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 16),
                DayRow(
                  Strings.appliesFrom,
                  DateTime.utc(_asOf.year, _asOf.month, _asOf.day),
                  busy
                      ? null
                      : (day) => setState(
                          () => _asOf = DateTime.utc(day!.year, day.month, day.day, _asOf.hour, _asOf.minute),
                        ),
                ),
                Align(
                  alignment: AlignmentDirectional.centerEnd,
                  child: OutlinedButton(
                    onPressed: busy ? null : _pickTime,
                    child: Text(Strings.moment(_asOf).substring(11)),
                  ),
                ),
                Text(
                  _ahead ? Strings.rateNotYet : Strings.appliesFromHint,
                  style: TextStyle(color: _ahead ? Theme.of(context).colorScheme.error : null),
                ),
                const SizedBox(height: 16),
                DropdownButtonFormField<api.FxRateOrigin>(
                  initialValue: _origin,
                  isExpanded: true,
                  decoration: const InputDecoration(labelText: Strings.whereItComesFrom, border: OutlineInputBorder()),
                  items: [
                    for (final o in [api.FxRateOrigin.USER_PROVIDED, api.FxRateOrigin.SIMULATED])
                      DropdownMenuItem(value: o, child: Text(Strings.fxOriginChoice(o))),
                  ],
                  onChanged: busy ? null : (o) => setState(() => _origin = o ?? _origin),
                ),
                const SizedBox(height: 16),
                if (valid)
                  Text(Strings.fxRate(_from, _typed, widget.base), style: const TextStyle(fontWeight: FontWeight.w600)),
                const Text(Strings.rateNeverChanged),
                if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                const SizedBox(height: 16),
                FilledButton(onPressed: busy || !valid || _ahead ? null : _save, child: const Text(Strings.saveRate)),
                if (busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );
}
