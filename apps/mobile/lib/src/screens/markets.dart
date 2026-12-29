import 'dart:async';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/payoff.dart';
import '../widgets/price_history.dart';
import 'corporate_actions.dart';
import 'emergency_stop.dart';
import 'options.dart';
import 'price_alerts.dart';
import 'watchlists.dart';

/// Instruments and their latest prices, as the market data service reports them.
///
/// Every price names where it came from, and a stale price is marked, never hidden.
class MarketsSection extends StatefulWidget {
  const MarketsSection({super.key, required this.session, required this.onTrade});

  final SessionController session;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<MarketsSection> createState() => _MarketsSectionState();
}

class _MarketsSectionState extends State<MarketsSection> {
  final _search = TextEditingController();
  final List<api.Instrument> _instruments = [];
  final Map<String, api.Quote> _quotes = {};
  Timer? _debounce;
  String? _nextCursor;
  ApiFailure? _failure;
  bool _loading = true;
  int _generation = 0;

  Backend get _backend => widget.session.backend;

  @override
  void initState() {
    super.initState();
    _load(reset: true);
  }

  @override
  void dispose() {
    _debounce?.cancel();
    _search.dispose();
    super.dispose();
  }

  void _open(Widget screen) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));

  void _searchChanged(String _) {
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 350), () => _load(reset: true));
  }

  Future<void> _load({required bool reset}) async {
    // A newer search makes an older answer irrelevant.
    final generation = ++_generation;
    setState(() {
      _loading = true;
      _failure = null;
    });
    try {
      final page = await _backend.instruments(query: _search.text.trim(), cursor: reset ? null : _nextCursor);
      final quotes = page.items.isEmpty
          ? const <api.Quote>[]
          : await _backend.quotes([for (final i in page.items) i.instrumentId]);
      if (!mounted || generation != _generation) return;
      setState(() {
        if (reset) {
          _instruments.clear();
          _quotes.clear();
        }
        _instruments.addAll(page.items);
        for (final quote in quotes) {
          _quotes[quote.instrumentId] = quote;
        }
        _nextCursor = page.nextCursor;
        _loading = false;
      });
    } on ApiFailure catch (failure) {
      widget.session.reportFailure(failure);
      if (!mounted || generation != _generation) return;
      setState(() {
        _failure = failure;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
          child: TextField(
            controller: _search,
            onChanged: _searchChanged,
            textInputAction: TextInputAction.search,
            autocorrect: false,
            decoration: const InputDecoration(
              hintText: Strings.searchInstruments,
              prefixIcon: Icon(Icons.search),
              border: OutlineInputBorder(),
              isDense: true,
            ),
          ),
        ),
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 8),
          child: Wrap(
            children: [
              TextButton.icon(
                onPressed: () => _open(WatchlistsScreen(session: widget.session, onTrade: widget.onTrade)),
                icon: const Icon(Icons.star_outline),
                label: const Text(Strings.myLists),
              ),
              TextButton.icon(
                onPressed: () => _open(PriceAlertsScreen(session: widget.session)),
                icon: const Icon(Icons.add_alert_outlined),
                label: const Text(Strings.priceAlerts),
              ),
            ],
          ),
        ),
        if (_loading) const LinearProgressIndicator(minHeight: 2) else const SizedBox(height: 2),
        Expanded(
          child: RefreshIndicator(
            onRefresh: () => _load(reset: true),
            child: ListView(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
              children: [
                if (_failure != null)
                  FailureView(failure: _failure!, onRetry: () => _load(reset: true), compact: _instruments.isNotEmpty),
                if (_instruments.isEmpty && !_loading && _failure == null) ...[
                  const SizedBox(height: 48),
                  Text(Strings.noInstruments, style: theme.textTheme.titleMedium, textAlign: TextAlign.center),
                ],
                for (final notice in {
                  for (final instrument in _instruments) ...[
                    ?instrument.sharingNotice,
                    ?_quotes[instrument.instrumentId]?.sharingNotice,
                  ],
                })
                  SharingNotice(notice),
                for (final instrument in _instruments)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: InstrumentCard(
                      instrument: instrument,
                      quote: _quotes[instrument.instrumentId],
                      onTap: () => Navigator.of(context).push(
                        MaterialPageRoute<void>(
                          builder: (_) => InstrumentScreen(
                            session: widget.session,
                            instrument: instrument,
                            onTrade: widget.onTrade,
                          ),
                        ),
                      ),
                    ),
                  ),
                if (_nextCursor != null)
                  TextButton(
                    onPressed: _loading ? null : () => _load(reset: false),
                    child: const Text(Strings.loadMore),
                  ),
              ],
            ),
          ),
        ),
      ],
    );
  }
}

/// One instrument with its latest price and where that price came from.
class InstrumentCard extends StatelessWidget {
  const InstrumentCard({super.key, required this.instrument, required this.quote, required this.onTap});

  final api.Instrument instrument;
  final api.Quote? quote;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final quote = this.quote;
    return Card(
      clipBehavior: Clip.antiAlias,
      child: FigureTile(
        onTap: onTap,
        title: Text(instrument.symbol),
        subtitle: Text([?instrument.name, instrument.venue, Strings.assetClass(instrument.assetClass)].join(' · ')),
        figures: Column(
          mainAxisSize: MainAxisSize.min,
          mainAxisAlignment: MainAxisAlignment.center,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Text(
              Strings.amount(quote?.last, quote?.currency ?? instrument.quoteCurrency),
              style: theme.textTheme.titleSmall?.copyWith(fontFeatures: const [FontFeature.tabularFigures()]),
            ),
            const SizedBox(height: 2),
            if (quote != null) PriceSourceLabel(source: quote.dataSource, stale: quote.stale),
          ],
        ),
      ),
    );
  }
}

/// Names where a price came from and, when it is too old, says so in words as well as colour.
class PriceSourceLabel extends StatelessWidget {
  const PriceSourceLabel({super.key, required this.source, required this.stale});

  final api.DataSource source;
  final bool stale;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.textTheme.labelSmall?.copyWith(color: theme.colorScheme.onSurfaceVariant);
    return Wrap(
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        if (stale) ...[
          Icon(Icons.schedule, size: 12, color: SemanticColors.of(context).warning),
          const SizedBox(width: 2),
          Text(Strings.stale, style: muted?.copyWith(fontWeight: FontWeight.w700)),
          Text(' · ', style: muted),
        ],
        Text(Strings.dataSource(source), style: muted),
      ],
    );
  }
}

/// One instrument: its latest quote, its price history and the rules an order for it must follow.
class InstrumentScreen extends StatefulWidget {
  const InstrumentScreen({super.key, required this.session, required this.instrument, required this.onTrade});

  final SessionController session;
  final api.Instrument instrument;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<InstrumentScreen> createState() => _InstrumentScreenState();
}

class _InstrumentScreenState extends State<InstrumentScreen> {
  final _history = GlobalKey<PriceHistoryState>();
  int _refreshed = 0;

  void _open(Widget screen) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));

  /// Once an alert is set, the list of alerts shows that it is watched.
  Future<void> _newAlert() async {
    final made = await Navigator.of(context).push(
      MaterialPageRoute<api.PriceAlert>(
        builder: (_) => PriceAlertFormScreen(session: widget.session, instrument: _instrument),
      ),
    );
    if (mounted && made != null) _open(PriceAlertsScreen(session: widget.session));
  }

  late api.Instrument _instrument = widget.instrument;
  api.Quote? _quote;
  ApiFailure? _failure;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    widget.session.screens.opened(api.ProductScreen.INSTRUMENT);
    _load();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _failure = null;
    });
    final backend = widget.session.backend;
    final id = widget.instrument.instrumentId;
    try {
      final instrument = await backend.instrument(id);
      final quotes = await backend.quotes([id]);
      if (!mounted) return;
      setState(() {
        _instrument = instrument;
        _quote = quotes.where((q) => q.instrumentId == id).firstOrNull;
        _loading = false;
      });
    } on ApiFailure catch (failure) {
      widget.session.reportFailure(failure);
      if (!mounted) return;
      setState(() {
        _failure = failure;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final instrument = _instrument;
    final quote = _quote;
    final currency = quote?.currency ?? instrument.quoteCurrency;
    Widget row(String label, String value) => FigureTile(
      dense: true,
      title: Text(label),
      figures: Text(
        value,
        style: theme.textTheme.bodyMedium?.copyWith(fontFeatures: const [FontFeature.tabularFigures()]),
      ),
    );
    return Scaffold(
      appBar: AppBar(
        title: Text(instrument.symbol),
        actions: [EmergencyStopAction(session: widget.session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: RefreshIndicator(
          onRefresh: () async {
            _history.currentState?.reload();
            setState(() => _refreshed++);
            await _load();
          },
          child: ListView(
            padding: const EdgeInsets.all(16),
            children: [
              Text(
                [?instrument.name, instrument.venue, Strings.assetClass(instrument.assetClass)].join(' · '),
                style: theme.textTheme.bodyMedium,
              ),
              if (instrument.status == api.InstrumentStatusEnum.ACTIVE && (widget.session.me?.canTrade ?? false)) ...[
                const SizedBox(height: 12),
                FilledButton(onPressed: () => widget.onTrade(instrument), child: const Text(Strings.trade)),
              ],
              const SizedBox(height: 4),
              Wrap(
                spacing: 8,
                children: [
                  TextButton.icon(
                    onPressed: () => _open(AddToListScreen(session: widget.session, instrument: instrument)),
                    icon: const Icon(Icons.star_outline),
                    label: const Text(Strings.addToList),
                  ),
                  if (instrument.status == api.InstrumentStatusEnum.ACTIVE)
                    TextButton.icon(
                      onPressed: _newAlert,
                      icon: const Icon(Icons.add_alert_outlined),
                      label: const Text(Strings.setPriceAlert),
                    ),
                ],
              ),
              if (_loading) const LinearProgressIndicator(minHeight: 2),
              if (_failure != null) FailureView(failure: _failure!, onRetry: _load, compact: true),
              SharingNotice(quote?.sharingNotice ?? instrument.sharingNotice),
              if (quote != null) ...[
                Text(Strings.lastPrice, style: theme.textTheme.labelMedium),
                Text(
                  Strings.amount(quote.last, currency),
                  style: theme.textTheme.headlineMedium?.copyWith(fontFeatures: const [FontFeature.tabularFigures()]),
                ),
                PriceSourceLabel(source: quote.dataSource, stale: quote.stale),
                if (quote.stale) ...[
                  const SizedBox(height: 8),
                  Text(Strings.staleDetail, style: theme.textTheme.bodySmall),
                ],
                const SizedBox(height: 12),
                Card(
                  child: Column(
                    children: [
                      row(Strings.bid, Strings.amount(quote.bid, currency)),
                      row(Strings.ask, Strings.amount(quote.ask, currency)),
                      row(Strings.volume, Strings.amount(quote.volume)),
                      row(Strings.asOf, Strings.moment(quote.asOf)),
                      row(Strings.priceSource, Strings.dataSource(quote.dataSource)),
                    ],
                  ),
                ),
              ] else if (!_loading && _failure == null)
                Text(Strings.noPrice, style: theme.textTheme.titleMedium),
              ContractTermsCard(session: widget.session, instrument: instrument, onTrade: widget.onTrade),
              if (PayoffCard.appliesTo(instrument))
                PayoffCard(session: widget.session, instrument: instrument, refresh: _refreshed),
              OptionsLink(session: widget.session, instrument: instrument, onTrade: widget.onTrade),
              PriceHistory(key: _history, session: widget.session, instrument: instrument),
              CorporateActionsCard(session: widget.session, instrument: instrument),
              Padding(
                padding: const EdgeInsets.fromLTRB(4, 24, 4, 8),
                child: Text(Strings.tradingRules, style: theme.textTheme.titleSmall),
              ),
              Card(
                child: Column(
                  children: [
                    row(Strings.tickSize, Strings.amount(instrument.tickSize, instrument.quoteCurrency)),
                    row(Strings.lotSize, Strings.amount(instrument.lotSize)),
                    if (instrument.minQuantity != null)
                      row(Strings.minQuantity, Strings.amount(instrument.minQuantity)),
                    if (instrument.calendar != null) row(Strings.calendar, instrument.calendar!),
                    row(Strings.status, Strings.humanise(instrument.status.toString())),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
