import 'dart:async';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'markets.dart';
import 'orders.dart';

/// Enter an order, review its cost and risk check, then place it on the simulated venue.
class OrderTicketScreen extends StatefulWidget {
  const OrderTicketScreen({
    super.key,
    required this.session,
    required this.flow,
    required this.account,
    this.instrumentId,
    this.proposed,
  });

  final SessionController session;
  final OrderFlow flow;
  final api.Account account;
  final String? instrumentId;

  /// An order worked out elsewhere, to start from. The person still reviews and places it.
  final api.OrderRequest? proposed;

  @override
  State<OrderTicketScreen> createState() => _OrderTicketScreenState();
}

class _OrderTicketScreenState extends State<OrderTicketScreen> {
  /// After this long the preview must be read again before the order can be placed.
  static const _previewGoodFor = Duration(seconds: 30);

  late final _quantity = TextEditingController(text: widget.proposed?.quantity);
  late final _limit = TextEditingController(text: widget.proposed?.limitPrice);
  late final _stop = TextEditingController(text: widget.proposed?.stopPrice);
  late String? _instrumentId = widget.proposed?.instrumentId ?? widget.instrumentId;
  late api.Side _side = widget.proposed?.side ?? api.Side.BUY;
  late api.OrderType _type = widget.proposed?.type ?? api.OrderType.LIMIT;
  late api.TimeInForce _timeInForce = widget.proposed?.timeInForce ?? api.TimeInForce.DAY;
  Timer? _ageing;
  bool _old = false;

  OrderFlow get _flow => widget.flow;

  @override
  void initState() {
    super.initState();
    if (_flow.review != null) _flow.leaveReview();
  }

  @override
  void dispose() {
    _ageing?.cancel();
    _quantity.dispose();
    _limit.dispose();
    _stop.dispose();
    super.dispose();
  }

  Future<void> _preview(Future<void> Function() ask) async {
    await ask();
    if (!mounted || _flow.failure != null) return;
    _ageing?.cancel();
    setState(() => _old = false);
    _ageing = Timer(_previewGoodFor, () => setState(() => _old = true));
  }

  Future<void> _finish(Future<api.Order?> Function() action) async {
    final order = await action();
    if (!mounted || order == null) return;
    unawaited(
      Navigator.of(context).pushReplacement(
        MaterialPageRoute<void>(
          builder: (_) => OrderScreen(session: widget.session, orderId: order.orderId),
        ),
        // Tells the screen that opened the ticket that an order was placed.
        result: order.orderId,
      ),
    );
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([_flow, _quantity, _limit, _stop]),
    builder: (context, _) {
      final unconfirmed = _flow.unconfirmed;
      final review = _flow.review;
      // While the order is on its way the review stays on screen.
      final waiting = unconfirmed != null && !(_flow.busy && review != null);
      return PopScope(
        canPop: waiting || review == null,
        onPopInvokedWithResult: (didPop, _) {
          if (!didPop && !_flow.busy) _flow.leaveReview();
        },
        child: Scaffold(
          appBar: AppBar(
            title: Text(
              waiting ? Strings.orderNotConfirmed : (review == null ? Strings.newOrder : Strings.reviewTitle),
            ),
            actions: [EmergencyStopAction(session: widget.session)],
            bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
          ),
          body: SafeArea(
            child: SingleChildScrollView(
              // Each step opens at its top, however far down the one before was read.
              key: ValueKey((waiting, review != null)),
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: waiting
                    ? _unconfirmed(unconfirmed)
                    : (review == null ? _form(context) : _review(context, review.request, review.preview)),
              ),
            ),
          ),
        ),
      );
    },
  );

  // Entering the order.

  List<Widget> _form(BuildContext context) {
    final id = _instrumentId;
    if (id == null) {
      return [InstrumentSearch(session: widget.session, onPick: (picked) => setState(() => _instrumentId = picked))];
    }
    return [
      InstrumentBuilder(
        key: ValueKey(id),
        backend: widget.session.backend,
        id: id,
        builder: (context, instrument) => _fields(context, id, instrument),
      ),
    ];
  }

  static String? _problem(String typed, String? step, String unit) {
    final text = TypedNumber.clean(typed);
    if (text.isEmpty) return null;
    if (!TypedNumber.isPositive(text)) return Strings.positiveNumber;
    if (step != null && !TypedNumber.isMultipleOf(text, step)) return Strings.multipleOf('$step$unit');
    return null;
  }

  Widget _fields(BuildContext context, String id, api.Instrument? rules) {
    final currency = rules?.quoteCurrency;
    final unit = currency == null ? '' : ' $currency';
    final quantityProblem = _problem(_quantity.text, rules?.lotSize, '');
    final limitProblem = _type.hasLimit ? _problem(_limit.text, rules?.tickSize, unit) : null;
    final stopProblem = _type.hasStop ? _problem(_stop.text, rules?.tickSize, unit) : null;
    bool filled(TextEditingController c) => TypedNumber.clean(c.text).isNotEmpty;
    final ready =
        filled(_quantity) &&
        (!_type.hasLimit || filled(_limit)) &&
        (!_type.hasStop || filled(_stop)) &&
        quantityProblem == null &&
        limitProblem == null &&
        stopProblem == null;
    final busy = _flow.busy;
    final terms = (
      instrumentId: id,
      side: _side,
      type: _type,
      quantity: TypedNumber.clean(_quantity.text),
      limitPrice: _type.hasLimit ? TypedNumber.clean(_limit.text) : null,
      stopPrice: _type.hasStop ? TypedNumber.clean(_stop.text) : null,
      timeInForce: _timeInForce,
    );

    Widget number(TextEditingController controller, String label, String? problem, String? hint) => Padding(
      padding: const EdgeInsets.only(top: 16),
      child: TextField(
        controller: controller,
        enabled: !busy,
        keyboardType: const TextInputType.numberWithOptions(decimal: true),
        decoration: InputDecoration(
          labelText: label,
          errorText: problem,
          helperText: hint,
          border: const OutlineInputBorder(),
        ),
      ),
    );

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ValueRow(Strings.account, widget.account.name),
        const SizedBox(height: 8),
        _ChosenInstrument(
          session: widget.session,
          id: id,
          instrument: rules,
          onChange: busy ? null : () => setState(() => _instrumentId = null),
        ),
        const SizedBox(height: 16),
        SegmentedButton<api.Side>(
          segments: [for (final side in api.Side.values) ButtonSegment(value: side, label: Text(Strings.side(side)))],
          selected: {_side},
          onSelectionChanged: busy ? null : (chosen) => setState(() => _side = chosen.single),
        ),
        const SizedBox(height: 16),
        DropdownButtonFormField<api.OrderType>(
          initialValue: _type,
          isExpanded: true,
          decoration: InputDecoration(
            labelText: Strings.orderTypeLabel,
            helperText: Strings.orderTypeHelp(_type),
            helperMaxLines: 3,
            border: const OutlineInputBorder(),
          ),
          items: [
            for (final type in api.OrderType.values)
              DropdownMenuItem(value: type, child: Text(Strings.orderType(type))),
          ],
          onChanged: busy ? null : (type) => setState(() => _type = type ?? _type),
        ),
        number(
          _quantity,
          Strings.quantityLabel,
          quantityProblem,
          rules == null ? null : '${Strings.lotSize} ${Strings.amount(rules.lotSize)}',
        ),
        if (_type.hasStop)
          number(_stop, [Strings.stopPrice, if (currency != null) '($currency)'].join(' '), stopProblem, null),
        if (_type.hasLimit)
          number(
            _limit,
            [Strings.limitPrice, if (currency != null) '($currency)'].join(' '),
            limitProblem,
            rules == null ? null : '${Strings.tickSize} ${Strings.amount(rules.tickSize)}',
          ),
        const SizedBox(height: 16),
        DropdownButtonFormField<api.TimeInForce>(
          initialValue: _timeInForce,
          isExpanded: true,
          decoration: const InputDecoration(labelText: Strings.validFor, border: OutlineInputBorder()),
          items: [
            for (final choice in api.TimeInForce.values)
              DropdownMenuItem(value: choice, child: Text(Strings.timeInForce(choice))),
          ],
          onChanged: busy ? null : (choice) => setState(() => _timeInForce = choice ?? _timeInForce),
        ),
        if (_flow.failure != null) FailureView(failure: _flow.failure!, compact: true),
        const SizedBox(height: 16),
        FilledButton(
          onPressed: busy || !ready ? null : () => _preview(() => _flow.preview(terms)),
          child: const Text(Strings.reviewOrder),
        ),
        if (busy) const LinearProgressIndicator(minHeight: 2),
        const SizedBox(height: 8),
        Text(Strings.nothingSentYet, style: Theme.of(context).textTheme.bodySmall),
      ],
    );
  }

  // Reviewing it.

  List<Widget> _review(BuildContext context, api.OrderRequest request, api.OrderPreview preview) {
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    final failed = preview.riskChecks.where((c) => !c.passed).toList();
    final reasons = preview.reasonCodes.map(Strings.reasonCode).join(', ');
    final busy = _flow.busy;
    final mustCheckAgain = _old || !preview.wouldBeAccepted;
    return [
      OrderTermsView.request(request, backend: widget.session.backend, accountName: widget.account.name),
      const Divider(height: 32),
      Row(
        children: [
          Expanded(child: Text(Strings.estimate, style: theme.textTheme.titleMedium)),
          if (preview.simulated) const SimulatedBadge(),
        ],
      ),
      if (preview.contract case final contract?) ...[
        Text(Strings.mostItCanLose, style: theme.textTheme.titleSmall),
        Text(Strings.money(contract.largestLoss), style: theme.textTheme.headlineSmall),
        Text(Strings.lossNote, style: theme.textTheme.bodySmall),
        const SizedBox(height: 8),
        ValueRow(Strings.marginForOrder, Strings.money(contract.margin)),
        ValueRow(Strings.marginInTotal, Strings.money(contract.marginInTotal)),
        ValueRow(Strings.freeCash, contract.freeCash == null ? Strings.notKnown : Strings.money(contract.freeCash)),
        Text(
          [Strings.marginNote, if (contract.basis == 'ASSUMED') Strings.marginAssumed].join(' '),
          style: theme.textTheme.bodySmall,
        ),
        const Divider(height: 32),
      ],
      ValueRow(Strings.orderValue, Strings.money(preview.estimatedNotional)),
      ChargesView(preview.estimatedCosts),
      if (preview.margin case final margin? when preview.contract == null) ...[
        ValueRow(Strings.ownMoneyTiedUp, Strings.money(margin.requiredByOrder)),
        ValueRow(Strings.ownMoneyLeft, Strings.money(margin.left)),
        Text(Strings.ownMoneyNote(margin.maxLeverage), style: theme.textTheme.bodySmall),
      ],
      SharingNotice(preview.sharingNotice),
      Text(
        [if (!request.type.hasLimit) Strings.orderValueIsHighest, Strings.chargesNote].join(' '),
        style: theme.textTheme.bodySmall,
      ),
      const Divider(height: 32),
      Row(
        children: [
          Expanded(child: Text(Strings.riskCheckTitle, style: theme.textTheme.titleMedium)),
          StatusChip(
            preview.wouldBeAccepted ? Strings.wouldBeAccepted : Strings.wouldBeRefused,
            color: preview.wouldBeAccepted ? colors.positive : colors.negative,
          ),
        ],
      ),
      for (final check in failed)
        ListTile(
          contentPadding: EdgeInsets.zero,
          leading: Icon(Icons.block, color: colors.negative),
          title: Text(Strings.riskCheck(check.check)),
          subtitle: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (check.limit case final limit?)
                Text(Strings.checkAgainstLimit(limit, check.observed ?? Strings.notKnown)),
              if (Strings.riskCheckHelp(check.check) case final help?) Text(help),
            ],
          ),
        ),
      if (!preview.wouldBeAccepted && failed.isEmpty) Text(reasons.isEmpty ? Strings.reasonNotReadable : reasons),
      Text(Strings.checksPassed(preview.riskChecks.length - failed.length), style: theme.textTheme.bodySmall),
      if (preview.quoteStale) const WarningNote(Strings.priceOutOfDate),
      if (_flow.failure != null) FailureView(failure: _flow.failure!, compact: true),
      if (_old) const WarningNote(Strings.estimateOld),
      const SizedBox(height: 16),
      if (mustCheckAgain)
        FilledButton(onPressed: busy ? null : () => _preview(_flow.previewAgain), child: const Text(Strings.checkAgain))
      else
        FilledButton(
          onPressed: busy ? null : () => _finish(_flow.place),
          child: Text(Strings.placeSimulated(request.side)),
        ),
      if (busy) const LinearProgressIndicator(minHeight: 2),
      TextButton(onPressed: busy ? null : _flow.leaveReview, child: const Text(Strings.back)),
    ];
  }

  // Finding out what happened to it.

  List<Widget> _unconfirmed(api.OrderRequest request) => [
    const WarningNote(Strings.noAnswer),
    OrderTermsView.request(request, backend: widget.session.backend, accountName: widget.account.name),
    const SizedBox(height: 8),
    if (_flow.absent) const Text(Strings.noRecord),
    if (_flow.failure != null) FailureView(failure: _flow.failure!, compact: true),
    const SizedBox(height: 16),
    if (_flow.absent) ...[
      FilledButton(onPressed: _flow.busy ? null : () => _finish(_flow.sendAgain), child: const Text(Strings.sendAgain)),
      TextButton(onPressed: _flow.busy ? null : () => _finish(_flow.check), child: const Text(Strings.checkOrder)),
    ] else
      FilledButton(onPressed: _flow.busy ? null : () => _finish(_flow.check), child: const Text(Strings.checkOrder)),
    if (_flow.busy) const LinearProgressIndicator(minHeight: 2),
  ];
}

/// Finds an instrument that can be traded. The server searches; the phone filters nothing
/// but the ones that are suspended or delisted.
class InstrumentSearch extends StatefulWidget {
  const InstrumentSearch({super.key, required this.session, required this.onPick});

  final SessionController session;
  final ValueChanged<String> onPick;

  @override
  State<InstrumentSearch> createState() => _InstrumentSearchState();
}

class _InstrumentSearchState extends State<InstrumentSearch> {
  final _text = TextEditingController();
  late final _found = Loader(
    widget.session,
    () async =>
        (await widget.session.backend.instruments(query: _text.text.trim())).items
            .where((i) => i.status == api.InstrumentStatusEnum.ACTIVE)
            .toList(),
  );
  Timer? _typing;

  @override
  void initState() {
    super.initState();
    _found.load();
  }

  @override
  void dispose() {
    _typing?.cancel();
    _found.dispose();
    _text.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _found,
    builder: (context, _) {
      final rows = _found.value?.$1 ?? const <api.Instrument>[];
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          TextField(
            controller: _text,
            autocorrect: false,
            textInputAction: TextInputAction.search,
            decoration: const InputDecoration(
              labelText: Strings.instrument,
              hintText: Strings.searchInstruments,
              prefixIcon: Icon(Icons.search),
              border: OutlineInputBorder(),
            ),
            onChanged: (_) {
              _typing?.cancel();
              _typing = Timer(const Duration(milliseconds: 300), _found.load);
            },
          ),
          if (_found.loading) const LinearProgressIndicator(minHeight: 2),
          if (_found.failure != null) FailureView(failure: _found.failure!, onRetry: _found.load, compact: true),
          if (rows.isEmpty && !_found.loading && _found.failure == null)
            const Padding(padding: EdgeInsets.all(16), child: Text(Strings.noInstruments)),
          for (final row in rows)
            ListTile(
              title: Text(row.symbol),
              subtitle: Text([?row.name, row.venue].join(' · ')),
              onTap: () => widget.onPick(row.instrumentId),
            ),
        ],
      );
    },
  );
}

class _ChosenInstrument extends StatefulWidget {
  const _ChosenInstrument({required this.session, required this.id, required this.instrument, required this.onChange});

  final SessionController session;
  final String id;
  final api.Instrument? instrument;
  final VoidCallback? onChange;

  @override
  State<_ChosenInstrument> createState() => _ChosenInstrumentState();
}

class _ChosenInstrumentState extends State<_ChosenInstrument> {
  late final _quote = Loader(
    widget.session,
    () async =>
        (await widget.session.backend.quotes([widget.id])).where((q) => q.instrumentId == widget.id).firstOrNull,
  );

  @override
  void initState() {
    super.initState();
    _quote.load();
  }

  @override
  void dispose() {
    _quote.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Card(
    child: Padding(
      padding: const EdgeInsets.all(12),
      child: ListenableBuilder(
        listenable: _quote,
        builder: (context, _) {
          final quote = _quote.value?.$1;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(
                      widget.instrument == null
                          ? widget.id
                          : '${widget.instrument!.symbol} · ${widget.instrument!.venue}',
                      style: Theme.of(context).textTheme.titleMedium,
                    ),
                  ),
                  TextButton(onPressed: widget.onChange, child: const Text(Strings.change)),
                ],
              ),
              if (_quote.failure != null)
                FailureView(failure: _quote.failure!, onRetry: _quote.load, compact: true)
              else if (quote != null) ...[
                ValueRow(Strings.bid, Strings.amount(quote.bid, quote.currency)),
                ValueRow(Strings.ask, Strings.amount(quote.ask, quote.currency)),
                ValueRow(Strings.lastPrice, Strings.amount(quote.last, quote.currency)),
                PriceSourceLabel(source: quote.dataSource, stale: quote.stale),
                SharingNotice(quote.sharingNotice),
                if (quote.stale) const WarningNote(Strings.staleDetail),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        '${Strings.asOf} ${Strings.moment(quote.asOf)}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ),
                    IconButton(
                      icon: const Icon(Icons.refresh),
                      tooltip: Strings.refreshPrice,
                      onPressed: _quote.loading ? null : _quote.load,
                    ),
                  ],
                ),
              ] else if (_quote.value != null)
                const Text(Strings.noPriceSoRefused),
            ],
          );
        },
      ),
    ),
  );
}
