import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../risk/permitted.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'order_ticket.dart';

/// Asks which orders would bring an account to chosen shares, inside an approved permission.
///
/// The order manager sizes the orders and shows each to risk. Nothing is placed here: a person
/// opens each order in the ticket, where it is reviewed and checked again like any other.
class RebalanceScreen extends StatefulWidget {
  const RebalanceScreen({super.key, required this.session, required this.flow, required this.account});

  final SessionController session;
  final OrderFlow flow;
  final api.Account account;

  @override
  State<RebalanceScreen> createState() => _RebalanceScreenState();
}

class _RebalanceScreenState extends State<RebalanceScreen> {
  late final _permitted = Loader(widget.session, () => readPermitted(widget.session, widget.account.accountId));
  late final _request = Submission(widget.session);
  final _capital = TextEditingController();
  Map<String, TextEditingController> _weights = const {};
  Permitted? _chosen;
  api.RebalanceProposal? _proposal;

  /// Instruments whose proposed order was placed from here, so it is not placed twice.
  final Set<String> _placed = {};

  @override
  void initState() {
    super.initState();
    _permitted.load();
  }

  @override
  void dispose() {
    _permitted.dispose();
    _request.dispose();
    _capital.dispose();
    for (final field in _weights.values) {
      field.dispose();
    }
    super.dispose();
  }

  void _choose(Permitted chosen) {
    final old = _weights;
    setState(() {
      _chosen = chosen;
      _capital.text = chosen.mandate.terms.maxCapital.amount;
      _weights = {for (final id in chosen.mandate.terms.instrumentIds) id: TextEditingController()};
      _proposal = null;
    });
    // The old fields are still on screen until the next frame.
    WidgetsBinding.instance.addPostFrameCallback((_) {
      for (final field in old.values) {
        field.dispose();
      }
    });
  }

  /// A proposal is only good for what was asked.
  void _changed() => setState(() => _proposal = null);

  static final _hundred = Decimal.fromInt(100);

  /// From 0 to 100, or null when the text is not that.
  static Decimal? _weight(String typed) {
    final text = TypedNumber.clean(typed);
    if (!TypedNumber.isPositive(text) && !RegExp(r'^0(\.0+)?$').hasMatch(text)) return null;
    final value = Decimal.parse(text);
    return value.compareTo(_hundred) <= 0 ? value : null;
  }

  bool get _capitalOk {
    final typed = TypedNumber.clean(_capital.text);
    return TypedNumber.isPositive(typed) &&
        _chosen != null &&
        Decimal.parse(typed).compareTo(Decimal.parse(_chosen!.mandate.terms.maxCapital.amount)) <= 0;
  }

  Map<String, String> get _targets => {
    for (final MapEntry(:key, :value) in _weights.entries)
      if (value.text.trim().isNotEmpty) key: TypedNumber.clean(value.text),
  };

  /// What is wrong with the shares together, once each one is a share.
  bool get _overHundred {
    var sum = Decimal.zero;
    for (final weight in _targets.values) {
      sum += _weight(weight) ?? Decimal.zero;
    }
    return sum.compareTo(_hundred) > 0;
  }

  Future<void> _propose() async {
    final chosen = _chosen!;
    final targets = _targets;
    final capital = TypedNumber.clean(_capital.text);
    final request = api.RebalanceRequest(
      accountId: widget.account.accountId,
      mandateId: chosen.mandate.mandateId,
      strategyVersionId: chosen.strategy.version.strategyVersionId,
      targets: [
        for (final MapEntry(:key, :value) in targets.entries) api.RebalanceTarget(instrumentId: key, weightPct: value),
      ],
      capital: api.Money(amount: capital, currency: chosen.mandate.terms.maxCapital.currency),
    );
    final proposal = await _request.send((
      request.mandateId,
      request.strategyVersionId,
      capital,
      targets.toString(),
    ), (key) => widget.session.backend.proposeRebalance(request, key: key));
    if (!mounted || proposal == null) return;
    setState(() {
      _proposal = proposal;
      _placed.clear();
    });
  }

  Future<void> _open(api.RebalanceLine line, api.OrderRequest order) async {
    // An order still without an answer is settled first; it may be another one.
    final waiting = widget.flow.unconfirmed;
    final orderId = await Navigator.of(context).push(
      MaterialPageRoute<String>(
        builder: (_) =>
            OrderTicketScreen(session: widget.session, flow: widget.flow, account: widget.account, proposed: order),
      ),
    );
    final other =
        waiting != null &&
        (waiting.instrumentId, waiting.side, waiting.quantity) != (order.instrumentId, order.side, order.quantity);
    if (mounted && orderId != null && !other) setState(() => _placed.add(line.instrumentId));
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.rebalance),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_permitted, _request, widget.flow]),
          builder: (context, _) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(widget.account.name, style: Theme.of(context).textTheme.titleLarge),
              const Text(Strings.rebalanceIntro),
              const SizedBox(height: 16),
              ..._form(context),
              if (_proposal case final proposal?) ..._shown(context, proposal),
            ],
          ),
        ),
      ),
    ),
  );

  List<Widget> _form(BuildContext context) {
    final busy = _request.busy;
    final permitted = _permitted.value?.$1;
    final chosen = _chosen;
    const gap = SizedBox(height: 16);
    final targets = _targets;
    final valid = targets.isNotEmpty && targets.values.every((w) => _weight(w) != null) && !_overHundred && _capitalOk;
    return [
      if (_permitted.failure != null)
        FailureView(failure: _permitted.failure!, onRetry: _permitted.load, compact: true),
      if (permitted == null) ...[
        if (_permitted.loading) const LinearProgressIndicator(minHeight: 2),
      ] else if (permitted.isEmpty) ...[
        const Text(Strings.noPermissionYet, style: TextStyle(fontWeight: FontWeight.w600)),
        const Text(Strings.rebalanceNeedsPermission),
      ] else
        DropdownButtonFormField<Permitted>(
          initialValue: chosen,
          isExpanded: true,
          decoration: const InputDecoration(labelText: Strings.botPermission, border: OutlineInputBorder()),
          items: [
            for (final p in permitted)
              DropdownMenuItem(
                value: p,
                child: Text(
                  '${p.strategy.name} · ${Strings.version(p.strategy.version.version)}',
                  overflow: TextOverflow.ellipsis,
                ),
              ),
          ],
          onChanged: busy ? null : (p) => _choose(p!),
        ),
      if (chosen != null) ...[
        gap,
        TextField(
          controller: _capital,
          enabled: !busy,
          onChanged: (_) => _changed(),
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: InputDecoration(
            labelText: '${Strings.toSpread} (${chosen.mandate.terms.maxCapital.currency})',
            errorText: _capitalOk ? null : Strings.capitalWithinPermission,
            errorMaxLines: 3,
            border: const OutlineInputBorder(),
          ),
        ),
        gap,
        const Text(Strings.sharesHelp),
        for (final MapEntry(key: id, value: field) in _weights.entries)
          Padding(
            padding: const EdgeInsets.only(top: 16),
            child: InstrumentBuilder(
              backend: widget.session.backend,
              id: id,
              builder: (context, instrument) => TextField(
                controller: field,
                enabled: !busy,
                onChanged: (_) => _changed(),
                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                decoration: InputDecoration(
                  labelText: Strings.shareOf(instrument?.symbol ?? id),
                  suffixText: '%',
                  errorText: field.text.trim().isEmpty || _weight(field.text) != null ? null : Strings.shareWrong,
                  border: const OutlineInputBorder(),
                ),
              ),
            ),
          ),
        if (_overHundred) const WarningNote(Strings.sharesOverHundred),
        if (_request.failure != null) FailureView(failure: _request.failure!, compact: true),
        gap,
        FilledButton(onPressed: busy || !valid ? null : _propose, child: const Text(Strings.seeProposal)),
        if (busy) const LinearProgressIndicator(minHeight: 2),
        Text(Strings.nothingSentYet, style: Theme.of(context).textTheme.bodySmall),
      ],
    ];
  }

  List<Widget> _shown(BuildContext context, api.RebalanceProposal proposal) {
    final small = Theme.of(context).textTheme.bodySmall;
    return [
      const Divider(height: 32),
      Row(
        children: [
          Expanded(child: Text(Strings.proposal, style: Theme.of(context).textTheme.titleMedium)),
          if (proposal.simulated) const SimulatedBadge(),
        ],
      ),
      ValueRow(Strings.notAllocated, Strings.percent(proposal.unallocatedPct)),
      Text('${Strings.asOf} ${Strings.moment(proposal.asOf)}', style: small),
      SharingNotice(proposal.sharingNotice),
      if (widget.flow.unconfirmed != null) const WarningNote(Strings.noAnswer),
      for (final line in proposal.lines)
        Card(
          margin: const EdgeInsets.only(top: 16),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: InstrumentBuilder(
              backend: widget.session.backend,
              id: line.instrumentId,
              builder: (context, instrument) => _line(line, instrument?.symbol ?? line.instrumentId),
            ),
          ),
        ),
      const SizedBox(height: 16),
      Text(Strings.proposalNote, style: small),
    ];
  }

  Widget _line(api.RebalanceLine line, String symbol) {
    final order = line.order;
    final sale = line.action == api.RebalanceLineActionEnum.SELL;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(switch (line.action) {
          api.RebalanceLineActionEnum.BUY || api.RebalanceLineActionEnum.SELL =>
            '${Strings.side(sale ? api.Side.SELL : api.Side.BUY)} ${Strings.amount(line.quantity)} $symbol',
          api.RebalanceLineActionEnum.NONE => '$symbol: ${Strings.nothingToDo}',
          _ => '$symbol: ${Strings.notProposed}',
        }, style: const TextStyle(fontWeight: FontWeight.w600)),
        ValueRow(Strings.wantedShare, '${Strings.percent(line.targetWeightPct)}, ${Strings.money(line.targetValue)}'),
        ValueRow(
          Strings.heldNow,
          [
            Strings.amount(line.currentQuantity),
            if (line.currentValue != null) Strings.money(line.currentValue),
          ].join(', '),
        ),
        if (line.estimatedNotional != null) ValueRow(Strings.orderValue, Strings.money(line.estimatedNotional)),
        if (line.reasonCodes.isNotEmpty) Text(line.reasonCodes.map(Strings.reasonCode).join(', ')),
        if (line.note != null) Text(line.note!),
        if (_placed.contains(line.instrumentId))
          const Text(Strings.orderWasPlaced)
        else if (order != null)
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: OutlinedButton(onPressed: () => _open(line, order), child: const Text(Strings.openInTicket)),
          ),
      ],
    );
  }
}
