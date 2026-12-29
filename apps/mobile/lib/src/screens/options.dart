import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'markets.dart';

/// What a future or an option is: its end, its strike and what it is written on.
class ContractTermsCard extends StatelessWidget {
  const ContractTermsCard({super.key, required this.session, required this.instrument, required this.onTrade});

  final SessionController session;
  final api.Instrument instrument;
  final ValueChanged<api.Instrument> onTrade;

  @override
  Widget build(BuildContext context) {
    final i = instrument;
    final underlying = i.underlyingInstrumentId;
    if (i.expiry == null && underlying == null) return const SizedBox.shrink();
    return Card(
      margin: const EdgeInsets.only(top: 16),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(Strings.aboutContract, style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            if (i.optionType case final type?) Text(Strings.optionMeaning(type)),
            if (i.strike != null) ValueRow(Strings.strikePrice, Strings.amount(i.strike, i.quoteCurrency)),
            if (i.expiry != null) ValueRow(Strings.contractEnds, Strings.moment(i.expiry!)),
            if (i.settlementType case final settled?) ValueRow(Strings.settledIn, Strings.settlement(settled)),
            if (underlying != null)
              InstrumentBuilder(
                backend: session.backend,
                id: underlying,
                builder: (context, on) => on == null
                    ? ValueRow(Strings.writtenOn, underlying)
                    : TextButton(
                        onPressed: () => _open(context, on),
                        child: Text('${Strings.writtenOn}: ${on.symbol}'),
                      ),
              ),
          ],
        ),
      ),
    );
  }

  void _open(BuildContext context, api.Instrument on) => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => InstrumentScreen(session: session, instrument: on, onTrade: onTrade),
    ),
  );
}

/// The way from an instrument to its futures and options. Nothing is shown for one without any.
class OptionsLink extends StatefulWidget {
  const OptionsLink({super.key, required this.session, required this.instrument, required this.onTrade});

  final SessionController session;
  final api.Instrument instrument;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<OptionsLink> createState() => _OptionsLinkState();
}

class _OptionsLinkState extends State<OptionsLink> {
  late final _chain = Loader(widget.session, () => widget.session.backend.optionChain(widget.instrument.instrumentId));

  @override
  void initState() {
    super.initState();
    // Nothing is written on a contract that is itself a future or an option.
    if (widget.instrument.underlyingInstrumentId == null) _chain.load();
  }

  @override
  void dispose() {
    _chain.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _chain,
    builder: (context, _) {
      if (_chain.failure case final failure?) {
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(Strings.futuresAndOptions),
            FailureView(failure: failure, onRetry: _chain.load, compact: true),
          ],
        );
      }
      final chain = _chain.value?.$1;
      if (chain == null || chain.expiries.isEmpty) return const SizedBox.shrink();
      return Align(
        alignment: AlignmentDirectional.centerStart,
        child: OutlinedButton(
          onPressed: () => Navigator.of(context).push(
            MaterialPageRoute<void>(
              builder: (_) =>
                  OptionChainScreen(session: widget.session, underlying: widget.instrument, onTrade: widget.onTrade),
            ),
          ),
          child: const Text(Strings.futuresAndOptions),
        ),
      );
    },
  );
}

/// The calls or puts of one expiry, strike by strike, with what moves their price.
///
/// Every figure is the server's. One it could not work out is said to be missing.
class OptionChainScreen extends StatefulWidget {
  const OptionChainScreen({super.key, required this.session, required this.underlying, required this.onTrade});

  final SessionController session;
  final api.Instrument underlying;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<OptionChainScreen> createState() => _OptionChainScreenState();
}

class _OptionChainScreenState extends State<OptionChainScreen> {
  /// Null for the nearest one, which the server chooses.
  DateTime? _day;
  api.OptionType _type = api.OptionType.CALL;
  late final _chain = Loader(
    widget.session,
    () => widget.session.backend.optionChain(widget.underlying.instrumentId, expiry: _day),
  );

  @override
  void initState() {
    super.initState();
    _chain.load();
  }

  @override
  void dispose() {
    _chain.dispose();
    super.dispose();
  }

  void _choose(DateTime? day) {
    setState(() => _day = day);
    _chain.load();
  }

  void _open(String instrumentId) => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => _ContractScreen(session: widget.session, instrumentId: instrumentId, onTrade: widget.onTrade),
    ),
  );

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(Strings.optionsOn(widget.underlying.symbol)),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: _chain,
        builder: (context, _) {
          final chain = _chain.value?.$1;
          return RefreshIndicator(
            onRefresh: _chain.load,
            child: ListView(
              padding: const EdgeInsets.all(16),
              children: [
                if (_chain.loading) const LinearProgressIndicator(minHeight: 2),
                if (_chain.failure != null)
                  FailureView(failure: _chain.failure!, onRetry: _chain.load, compact: chain != null),
                if (chain != null) ..._content(context, chain),
              ],
            ),
          );
        },
      ),
    ),
  );

  List<Widget> _content(BuildContext context, api.OptionChain chain) {
    final small = Theme.of(context).textTheme.bodySmall;
    final shown = chain.expiry?.toUtc();
    // While another expiry is on its way, or could not be read, these rows are of the one before.
    final current = _day == null || (shown != null && DateUtils.isSameDay(shown, _day));
    final legs = [
      for (final row in chain.rows)
        if ((_type == api.OptionType.CALL ? row.call : row.put) case final leg?) (row.strike, leg),
    ];
    return [
      if (chain.simulated) const Align(alignment: AlignmentDirectional.centerStart, child: SimulatedBadge()),
      SharingNotice(chain.sharingNotice),
      if (chain.simulated) const Text(Strings.formulaPrices),
      const SizedBox(height: 16),
      if (chain.expiries.isEmpty)
        const Text(Strings.noOptions)
      else ...[
        DropdownButtonFormField<DateTime>(
          key: ValueKey(chain.expiries.length),
          initialValue: _selected(chain),
          isExpanded: true,
          decoration: const InputDecoration(labelText: Strings.contractEnds, border: OutlineInputBorder()),
          items: [
            for (final e in chain.expiries) DropdownMenuItem(value: _utc(e.day), child: Text(Strings.day(e.day))),
          ],
          onChanged: _choose,
        ),
        const SizedBox(height: 16),
        SegmentedButton<api.OptionType>(
          segments: [
            for (final type in [api.OptionType.CALL, api.OptionType.PUT])
              ButtonSegment(value: type, label: Text(Strings.optionTypes(type))),
          ],
          selected: {_type},
          onSelectionChanged: (chosen) => setState(() => _type = chosen.single),
        ),
        const SizedBox(height: 8),
        Text(Strings.optionMeaning(_type)),
        if (current) ...[
          ValueRow(widget.underlying.symbol, Strings.amount(chain.underlyingPrice, chain.currency)),
          if (chain.futureInstrumentId case final future?)
            ListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text(Strings.futureOfExpiry),
              subtitle: Text(Strings.amount(chain.futurePrice, chain.currency)),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => _open(future),
            ),
          if (chain.lotSize != null) ValueRow(Strings.lotSize, Strings.amount(chain.lotSize)),
          const Divider(),
          for (final (strike, leg) in legs) _leg(strike, leg, chain.currency),
          if (legs.isEmpty) const Text(Strings.noOptions),
          const SizedBox(height: 8),
          Text(Strings.greeksNote, style: small),
          if (chain.volatility != null && chain.interestRate != null)
            Text(Strings.formulaInputs(chain.volatility!, chain.interestRate!), style: small),
          if (chain.asOf != null) Text('${Strings.asOf} ${Strings.moment(chain.asOf!)}', style: small),
        ],
      ],
    ];
  }

  /// A day of the contract is a calendar date. As a UTC day it is sent unchanged from every time zone.
  static DateTime _utc(DateTime day) => DateTime.utc(day.year, day.month, day.day);

  DateTime? _selected(api.OptionChain chain) {
    final days = [for (final e in chain.expiries) _utc(e.day)];
    final wanted = _day ?? chain.expiry?.toUtc();
    return days.where((d) => DateUtils.isSameDay(d, wanted)).firstOrNull;
  }

  Widget _leg(String strike, api.OptionLeg leg, String? currency) => ExpansionTile(
    key: PageStorageKey(leg.instrumentId),
    tilePadding: EdgeInsets.zero,
    title: Text(Strings.strikeAt(Strings.amount(strike, currency))),
    subtitle: Text(
      '${Strings.bid} ${Strings.amount(leg.bid)} · ${Strings.ask} ${Strings.amount(leg.ask)} · '
      'Delta ${Strings.amount(leg.delta)}',
    ),
    children: [
      ValueRow('Delta', Strings.amount(leg.delta)),
      ValueRow('Gamma', Strings.amount(leg.gamma)),
      ValueRow('Theta', Strings.amount(leg.theta)),
      ValueRow('Vega', Strings.amount(leg.vega)),
      Align(
        alignment: AlignmentDirectional.centerStart,
        child: TextButton(onPressed: () => _open(leg.instrumentId), child: Text(Strings.openContract(leg.symbol))),
      ),
    ],
  );
}

/// Reads a contract of the chain and shows it like every other instrument.
class _ContractScreen extends StatefulWidget {
  const _ContractScreen({required this.session, required this.instrumentId, required this.onTrade});

  final SessionController session;
  final String instrumentId;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<_ContractScreen> createState() => _ContractScreenState();
}

class _ContractScreenState extends State<_ContractScreen> {
  late final _instrument = Loader(widget.session, () => widget.session.backend.instrument(widget.instrumentId));

  @override
  void initState() {
    super.initState();
    _instrument.load();
  }

  @override
  void dispose() {
    _instrument.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _instrument,
    builder: (context, _) => switch (_instrument.value?.$1) {
      final found? => InstrumentScreen(session: widget.session, instrument: found, onTrade: widget.onTrade),
      null => Scaffold(
        appBar: AppBar(
          title: const Text(Strings.futuresAndOptions),
          actions: [EmergencyStopAction(session: widget.session)],
        ),
        body: _instrument.failure == null
            ? const LinearProgressIndicator(minHeight: 2)
            : FailureView(failure: _instrument.failure!, onRetry: _instrument.load),
      ),
    },
  );
}
