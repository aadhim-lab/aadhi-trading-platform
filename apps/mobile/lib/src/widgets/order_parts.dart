import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../strings.dart';
import 'form_parts.dart';

/// Reads an instrument once and builds with it; null while it is not known.
class InstrumentBuilder extends StatefulWidget {
  const InstrumentBuilder({super.key, required this.backend, required this.id, required this.builder});

  final Backend backend;
  final String id;
  final Widget Function(BuildContext context, api.Instrument? instrument) builder;

  @override
  State<InstrumentBuilder> createState() => _InstrumentBuilderState();
}

class _InstrumentBuilderState extends State<InstrumentBuilder> {
  late Future<api.Instrument?> _instrument = _read();

  Future<api.Instrument?> _read() async {
    try {
      return await widget.backend.knownInstrument(widget.id);
    } on ApiFailure {
      return null; // the ID is shown in place of the name
    }
  }

  @override
  void didUpdateWidget(InstrumentBuilder oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.id != widget.id) _instrument = _read();
  }

  @override
  Widget build(BuildContext context) =>
      FutureBuilder(future: _instrument, builder: (context, snapshot) => widget.builder(context, snapshot.data));
}

class OrderStateChip extends StatelessWidget {
  const OrderStateChip(this.state, {super.key});

  final api.OrderState state;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final scheme = Theme.of(context).colorScheme;
    return StatusChip(
      Strings.orderState(state),
      color: switch (state) {
        api.OrderState.UNKNOWN => colors.warning,
        api.OrderState.WORKING || api.OrderState.PARTIALLY_FILLED => scheme.primary,
        _ => scheme.outline,
      },
    );
  }
}

/// The order in full, as it was or will be sent.
class OrderTermsView extends StatelessWidget {
  OrderTermsView.request(api.OrderRequest r, {super.key, required this.backend, this.accountName})
    : terms = (
        instrumentId: r.instrumentId,
        side: r.side,
        type: r.type,
        quantity: r.quantity,
        limitPrice: r.limitPrice,
        stopPrice: r.stopPrice,
        timeInForce: r.timeInForce,
      );

  OrderTermsView.intent(api.OrderIntent i, {super.key, required this.backend})
    : accountName = null,
      terms = (
        instrumentId: i.instrumentId,
        side: i.side,
        type: i.type,
        quantity: i.quantity,
        limitPrice: i.limitPrice,
        stopPrice: i.stopPrice,
        timeInForce: i.timeInForce,
      );

  final Backend backend;
  final OrderTerms terms;
  final String? accountName;

  @override
  Widget build(BuildContext context) => InstrumentBuilder(
    backend: backend,
    id: terms.instrumentId,
    builder: (context, instrument) => Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (accountName != null) ValueRow(Strings.account, accountName!),
        ValueRow(
          Strings.instrument,
          instrument == null ? terms.instrumentId : '${instrument.symbol} · ${instrument.venue}',
        ),
        ValueRow(Strings.sideLabel, Strings.side(terms.side)),
        ValueRow(Strings.quantityLabel, Strings.amount(terms.quantity)),
        ValueRow(Strings.orderTypeLabel, Strings.orderType(terms.type)),
        if (terms.stopPrice != null)
          ValueRow(Strings.stopPrice, Strings.amount(terms.stopPrice, instrument?.quoteCurrency)),
        if (terms.limitPrice != null)
          ValueRow(Strings.limitPrice, Strings.amount(terms.limitPrice, instrument?.quoteCurrency)),
        ValueRow(Strings.validFor, Strings.timeInForce(terms.timeInForce)),
      ],
    ),
  );
}

/// The named charges, then the total as the server stated it. A charge the source did not give
/// is left out, never shown as zero.
class ChargesView extends StatelessWidget {
  const ChargesView(this.costs, {super.key, this.zeros = false});

  final api.CostBreakdown costs;

  /// Also lists the charges that were given as zero.
  final bool zeros;

  @override
  Widget build(BuildContext context) {
    final parts = [
      (Strings.brokerage, costs.brokerage),
      (Strings.exchangeCharges, costs.exchangeFees),
      (Strings.taxes, costs.taxes),
      (Strings.stampDuty, costs.stampDuty),
      (Strings.regulatorFees, costs.regulatoryFees),
      (Strings.depositoryCharges, costs.depository),
      (Strings.spread, costs.spread),
      (Strings.slippage, costs.slippage),
      (Strings.funding, costs.funding),
      (Strings.currencyConversion, costs.fx),
      (Strings.sentAgain, costs.executionFailure),
    ];
    return Column(
      children: [
        for (final (label, amount) in parts)
          if (amount != null && (zeros || TypedNumber.isPositive(amount.replaceFirst('-', ''))))
            ValueRow(label, Strings.amount(amount, costs.currency)),
        ValueRow(Strings.chargesTotal, Strings.amount(costs.total, costs.currency)),
      ],
    );
  }
}
