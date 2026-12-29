import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'adjustments.dart';
import 'fx_rates.dart';
import 'journal.dart';
import 'trade_checkup.dart';

/// What an account holds and what it has made or lost, as the ledger service reports it.
///
/// The phone adds nothing up. When the ledger cannot value the account (imported history
/// without a licensed price), no equity, market value or unrealised figure is shown at all.
class PortfolioSection extends StatefulWidget {
  const PortfolioSection({super.key, required this.session, this.accountId, this.active = true});

  final SessionController session;

  /// The account to open first; the first account when null.
  final String? accountId;

  /// True while this is the section on screen. It is read again each time it is opened,
  /// because an order may have filled since.
  final bool active;

  @override
  State<PortfolioSection> createState() => _PortfolioSectionState();
}

class _PortfolioSectionState extends State<PortfolioSection> {
  List<api.Account> _accounts = const [];
  late String? _accountId = widget.accountId;
  api.Portfolio? _portfolio;
  List<api.Position> _positions = const [];
  final Map<String, String> _symbols = {};
  ApiFailure? _failure;
  bool _loading = true;
  int _generation = 0;
  late final VoidCallback _stopListening;

  Backend get _backend => widget.session.backend;

  @override
  void initState() {
    super.initState();
    _load();
    // Read again on the way back when another section is shown.
    _stopListening = widget.session.live.listen({api.StreamTopic.portfolio, api.StreamTopic.fills}, () {
      if (widget.active) _load();
    });
  }

  @override
  void dispose() {
    _stopListening();
    super.dispose();
  }

  @override
  void didUpdateWidget(PortfolioSection oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.active && !oldWidget.active) _load();
  }

  Future<void> _load({String? accountId}) async {
    final generation = ++_generation;
    setState(() {
      _loading = true;
      _failure = null;
      if (accountId != null && accountId != _accountId) {
        _accountId = accountId;
        _portfolio = null;
        _positions = const [];
      }
    });
    try {
      final accounts = await _backend.allAccounts();
      final id = accounts.any((a) => a.accountId == _accountId) ? _accountId : accounts.firstOrNull?.accountId;
      api.Portfolio? portfolio;
      var positions = const <api.Position>[];
      if (id != null) {
        (portfolio, positions) = await _read(id);
        await _nameInstruments(positions);
      }
      if (!mounted || generation != _generation) return;
      setState(() {
        _accounts = accounts;
        _accountId = id;
        _portfolio = portfolio;
        _positions = positions;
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

  Future<(api.Portfolio, List<api.Position>)> _read(String accountId) => widget.session.forAccount(
    () async => (await _backend.portfolio(accountId), (await _backend.positions(accountId)).items),
  );

  bool _imported(String accountId) =>
      _accounts.any((a) => a.accountId == accountId && a.kind == api.AccountKind.IMPORTED);

  /// Positions carry an instrument ID. The symbol is looked up; a failed lookup leaves the ID.
  Future<void> _nameInstruments(List<api.Position> positions) async {
    final unknown = {for (final p in positions) p.instrumentId}.difference(_symbols.keys.toSet());
    await Future.wait([
      for (final id in unknown)
        _backend
            .instrument(id)
            .then((i) => _symbols[id] = i.symbol)
            .catchError((Object _) => id, test: (e) => e is ApiFailure),
    ]);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final portfolio = _portfolio;
    if (_loading && portfolio == null && _failure == null) return const Center(child: CircularProgressIndicator());
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (_accounts.length > 1)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: DropdownButtonFormField<String>(
                initialValue: _accountId,
                isExpanded: true,
                decoration: const InputDecoration(
                  labelText: Strings.account,
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: [for (final a in _accounts) DropdownMenuItem(value: a.accountId, child: Text(a.name))],
                onChanged: (id) => id == null ? null : _load(accountId: id),
              ),
            ),
          if (_loading) const LinearProgressIndicator(minHeight: 2),
          if (_failure != null) FailureView(failure: _failure!, onRetry: _load, compact: portfolio != null),
          if (_accounts.isEmpty && !_loading && _failure == null) ...[
            const SizedBox(height: 48),
            Text(Strings.noAccounts, style: theme.textTheme.titleMedium, textAlign: TextAlign.center),
            const Text(Strings.noAccountsDetail, textAlign: TextAlign.center),
          ],
          if (portfolio != null) ...[
            _Totals(portfolio: portfolio),
            FxRatesCard(session: widget.session, portfolio: portfolio, onRecorded: _load),
            if (_imported(portfolio.accountId))
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: OutlinedButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => TradeCheckupScreen(session: widget.session, accountId: portfolio.accountId),
                    ),
                  ),
                  child: const Text(Strings.checkup),
                ),
              ),
            Padding(
              padding: const EdgeInsets.fromLTRB(4, 24, 4, 8),
              child: Text(Strings.openPositions, style: theme.textTheme.titleSmall),
            ),
            if (_positions.isEmpty) const Padding(padding: EdgeInsets.all(4), child: Text(Strings.noPositions)),
            for (final notice in {for (final p in _positions) ?p.sharingNotice}) SharingNotice(notice),
            for (final position in _positions)
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: _PositionCard(
                  position: position,
                  symbol: _symbols[position.instrumentId] ?? position.instrumentId,
                  valued: portfolio.valuationComplete != false,
                ),
              ),
            AdjustmentsCard(
              key: ValueKey('adjustments-${portfolio.accountId}'),
              session: widget.session,
              accountId: portfolio.accountId,
              imported: !portfolio.simulated,
              refresh: _generation,
            ),
            NotesCard(
              key: ValueKey('notes-${portfolio.accountId}'),
              session: widget.session,
              accountId: portfolio.accountId,
              refresh: _generation,
            ),
          ],
        ],
      ),
    );
  }
}

class _Figure extends StatelessWidget {
  const _Figure(this.label, this.value, {this.direction = 0, this.large = false});

  final String label;
  final String value;

  /// -1 for a loss, 1 for a gain. The sign is already in [value]; colour only repeats it.
  final int direction;
  final bool large;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    final color = switch (direction) {
      1 => colors.positive,
      -1 => colors.negative,
      _ => null,
    };
    final style = (large ? theme.textTheme.headlineSmall : theme.textTheme.bodyLarge)?.copyWith(
      color: color,
      fontFeatures: const [FontFeature.tabularFigures()],
    );
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: large
          ? Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(label, style: theme.textTheme.labelMedium),
                Text(value, style: style),
              ],
            )
          : Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(child: Text(label)),
                const SizedBox(width: 12),
                Flexible(
                  child: Text(value, style: style, textAlign: TextAlign.end),
                ),
              ],
            ),
    );
  }
}

class _Totals extends StatelessWidget {
  const _Totals({required this.portfolio});

  final api.Portfolio portfolio;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final p = portfolio;
    final valued = p.valuationComplete != false;
    final confidence = p.sourceConfidence;
    final (realised, realisedDirection) = Strings.signedMoney(p.realizedPnl);
    final cash = p.cashTracked == false
        ? Strings.notTracked
        : (p.cash.isEmpty ? Strings.notTracked : p.cash.map(Strings.money).join('\n'));
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    [
                      Strings.modeName(p.mode),
                      if (confidence != null && !p.simulated) Strings.sourceConfidence(confidence),
                    ].join(' · '),
                    style: theme.textTheme.bodySmall,
                  ),
                ),
                if (p.simulated) const SimulatedBadge(),
              ],
            ),
            const SizedBox(height: 4),
            if (valued) ...[
              _Figure(Strings.equity, Strings.money(p.equity), large: true),
              if (p.netPnl != null) _signed(Strings.netPnl, p.netPnl),
              _Figure(Strings.realisedPnl, realised, direction: realisedDirection),
              _signed(Strings.unrealisedPnl, p.unrealizedPnl),
              if (p.positionsValue != null) _Figure(Strings.marketValue, Strings.money(p.positionsValue)),
            ] else ...[
              _Figure(Strings.positionsCost, Strings.money(p.positionsCost), large: true),
              _Figure(Strings.realisedPnl, realised, direction: realisedDirection),
            ],
            _Figure(Strings.feesRecorded, Strings.money(p.feesPaid)),
            _Figure(Strings.cash, cash),
            if (!valued) ...[const Divider(height: 24), Text(Strings.noMarketValue, style: theme.textTheme.bodyMedium)],
            for (final absence in p.absences.where((a) => !FxRatesCard.explains(a)))
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text(
                  '${Strings.humanise(absence.field)}: ${Strings.absence(absence.reason)}',
                  style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                ),
              ),
            const SizedBox(height: 8),
            SharingNotice(p.sharingNotice),
            Text(
              '${Strings.asOf} ${Strings.moment(p.asOf)}',
              style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
            ),
          ],
        ),
      ),
    );
  }

  static Widget _signed(String label, api.Money? money) {
    final (text, direction) = Strings.signedMoney(money);
    return _Figure(label, text, direction: direction);
  }
}

class _PositionCard extends StatelessWidget {
  const _PositionCard({required this.position, required this.symbol, required this.valued});

  final api.Position position;
  final String symbol;

  /// False when the ledger could not value the account: no market figure is shown then.
  final bool valued;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    final p = position;
    final hasValue = valued && p.marketValue != null;
    final priceAbsence = p.absences.where((a) => a.field.startsWith('market_')).firstOrNull;
    final (unrealised, direction) = Strings.signedMoney(p.unrealizedPnl);
    final numbers = theme.textTheme.titleSmall?.copyWith(fontFeatures: const [FontFeature.tabularFigures()]);
    return Card(
      child: FigureTile(
        title: Row(
          children: [
            Flexible(child: Text(symbol, overflow: TextOverflow.ellipsis)),
            if (p.simulated) ...[const SizedBox(width: 8), const SimulatedBadge()],
          ],
        ),
        subtitle: Text(
          '${Strings.quantity} ${Strings.amount(p.quantity)} · ${Strings.averageCost} ${Strings.money(p.averageCost)}',
        ),
        figures: Column(
          mainAxisSize: MainAxisSize.min,
          mainAxisAlignment: MainAxisAlignment.center,
          crossAxisAlignment: CrossAxisAlignment.end,
          children: hasValue
              ? [
                  Text(Strings.money(p.marketValue), style: numbers),
                  if (p.unrealizedPnl != null)
                    Text(
                      unrealised,
                      style: theme.textTheme.bodySmall?.copyWith(
                        color: direction > 0 ? colors.positive : (direction < 0 ? colors.negative : null),
                      ),
                    ),
                  if (p.priceStale) Text(Strings.stale, style: theme.textTheme.labelSmall),
                ]
              : [
                  Text(
                    priceAbsence == null ? Strings.noPriceYet : Strings.absence(priceAbsence.reason),
                    style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                  ),
                ],
        ),
      ),
    );
  }
}
