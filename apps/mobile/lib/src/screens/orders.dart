import 'dart:async';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/order_parts.dart';
import 'decision.dart';
import 'emergency_stop.dart';
import 'journal.dart';
import 'order_books.dart';

/// One order, followed while it is open.
class OrderScreen extends StatefulWidget {
  const OrderScreen({super.key, required this.session, required this.orderId});

  final SessionController session;
  final String orderId;

  @override
  State<OrderScreen> createState() => _OrderScreenState();
}

class _OrderScreenState extends State<OrderScreen> {
  late final _order = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.order(widget.orderId)),
  );
  late final _cancel = Submission(widget.session);
  late final ForegroundTimer _follow;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _order.load();
    _follow = ForegroundTimer(const Duration(seconds: 2), () {
      final state = _order.value?.$1.state;
      if (!_order.loading && (state == null || state.isOpen)) _order.load();
    }, live: widget.session.live);
    _stopListening = widget.session.live.listen({api.StreamTopic.orders, api.StreamTopic.fills}, _order.load);
  }

  @override
  void dispose() {
    _stopListening();
    _follow.dispose();
    _order.dispose();
    _cancel.dispose();
    super.dispose();
  }

  Future<void> _askToCancel() async {
    final sure = await showDialog<bool>(
      context: context,
      // Inside the workspace's navigator, so the app lock covers it too.
      useRootNavigator: false,
      builder: (context) => AlertDialog(
        title: const Text(Strings.cancelOrder),
        content: const Text(Strings.cancelOrderQuestion),
        actions: [
          TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text(Strings.keepOrder)),
          FilledButton(
            style: dangerButton(context),
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text(Strings.cancelThisOrder),
          ),
        ],
      ),
    );
    if (sure != true) return;
    await _cancel.send('cancel', (key) => widget.session.backend.cancelOrder(widget.orderId, key: key));
    if (mounted) await _order.load();
  }

  Future<void> _change(api.Order order) async {
    final next = await Navigator.of(context).push(
      MaterialPageRoute<String>(
        builder: (_) => ChangeOrderScreen(session: widget.session, order: order),
      ),
    );
    if (!mounted) return;
    if (next == null || next == widget.orderId) return _order.load();
    unawaited(
      Navigator.of(context).pushReplacement(
        MaterialPageRoute<void>(
          builder: (_) => OrderScreen(session: widget.session, orderId: next),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.order),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_order, _cancel]),
        builder: (context, _) {
          final order = _order.value?.$1;
          return RefreshIndicator(
            onRefresh: _order.load,
            child: SingleChildScrollView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (_order.failure != null)
                    FailureView(failure: _order.failure!, onRetry: _order.load, compact: order != null),
                  if (order != null)
                    ..._detail(context, order)
                  else if (_order.loading)
                    const LinearProgressIndicator(),
                ],
              ),
            ),
          );
        },
      ),
    ),
  );

  List<Widget> _detail(BuildContext context, api.Order order) {
    final theme = Theme.of(context);
    final reasons = order.reasonCodes.where((c) => c != api.ReasonCode.OK).map(Strings.reasonCode).join(', ');
    final refused = order.state == api.OrderState.RISK_REJECTED || order.state == api.OrderState.REJECTED;
    final note = switch (order.state) {
      api.OrderState.UNKNOWN => Strings.orderUnknown,
      api.OrderState.CANCEL_PENDING => Strings.orderCancelling,
      api.OrderState.REPLACE_PENDING => Strings.orderChanging,
      _ => null,
    };
    final mayAct = (widget.session.me?.canTrade ?? false) && order.state.isOpen;
    return [
      Wrap(
        spacing: 8,
        runSpacing: 4,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [OrderStateChip(order.state), if (order.simulated) const SimulatedBadge()],
      ),
      if (reasons.isNotEmpty)
        Padding(padding: const EdgeInsets.only(top: 8), child: Text(reasons))
      else if (refused)
        const Padding(padding: EdgeInsets.only(top: 8), child: Text(Strings.reasonNotReadable)),
      if (note != null) WarningNote(note),
      const SizedBox(height: 12),
      OrderTermsView.intent(order.intent, backend: widget.session.backend),
      const Divider(height: 32),
      ValueRow(Strings.filled, Strings.amount(order.filledQuantity)),
      ValueRow(Strings.stillOpen, Strings.amount(order.remainingQuantity)),
      ValueRow(
        Strings.averagePrice,
        order.averageFillPrice == null ? Strings.noneYet : Strings.money(order.averageFillPrice),
      ),
      for (final notice in {?order.sharingNotice, for (final f in order.fills) ?f.sharingNotice}) SharingNotice(notice),
      if (order.fills.isNotEmpty) ...[
        const Divider(height: 32),
        Text(Strings.fills, style: theme.textTheme.titleMedium),
        for (final fill in order.fills) ...[
          const SizedBox(height: 8),
          Text(
            Strings.fillAt(Strings.amount(fill.quantity), Strings.money(fill.price)),
            style: const TextStyle(fontWeight: FontWeight.w600),
          ),
          Text(Strings.moment(fill.executedAt), style: theme.textTheme.bodySmall),
          ChargesView(fill.fees),
        ],
      ],
      const SizedBox(height: 16),
      if (order.intent.decisionId case final decisionId?)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => DecisionScreen(session: widget.session, decisionId: decisionId),
              ),
            ),
            child: const Text(Strings.openDecision),
          ),
        ),
      SelectableText(
        '${Strings.placed} ${Strings.moment(order.createdAt)}\n'
        '${Strings.lastChanged} ${Strings.moment(order.updatedAt)}\n'
        '${Strings.reference}: ${order.orderId}',
        style: theme.textTheme.bodySmall,
      ),
      if (_cancel.failure != null) ...[
        FailureView(failure: _cancel.failure!, compact: true),
        if (_cancel.failure!.isOutcomeUnknown) const WarningNote(Strings.cancelNotConfirmed),
      ],
      if (mayAct) ...[
        const SizedBox(height: 16),
        if (order.state.isChangeable)
          OutlinedButton(onPressed: _cancel.busy ? null : () => _change(order), child: const Text(Strings.changeOrder)),
        if (order.state != api.OrderState.CANCEL_PENDING)
          TextButton(onPressed: _cancel.busy ? null : _askToCancel, child: const Text(Strings.cancelOrder)),
        if (_cancel.busy) const LinearProgressIndicator(minHeight: 2),
      ],
      if (!order.state.isOpen) OrderBooksCard(session: widget.session, order: order),
      NotesCard(session: widget.session, accountId: order.accountId, order: order),
    ];
  }
}

/// Changes quantity or price. The answer is a new order with its own risk check, and this
/// screen closes with its ID.
class ChangeOrderScreen extends StatefulWidget {
  const ChangeOrderScreen({super.key, required this.session, required this.order});

  final SessionController session;
  final api.Order order;

  @override
  State<ChangeOrderScreen> createState() => _ChangeOrderScreenState();
}

class _ChangeOrderScreenState extends State<ChangeOrderScreen> {
  late final _submission = Submission(widget.session);
  late final _intent = widget.order.intent;
  late final _quantity = TextEditingController(text: _intent.quantity);
  late final _limit = TextEditingController(text: _intent.limitPrice ?? '');
  late final _stop = TextEditingController(text: _intent.stopPrice ?? '');

  @override
  void dispose() {
    _submission.dispose();
    _quantity.dispose();
    _limit.dispose();
    _stop.dispose();
    super.dispose();
  }

  static String? _problem(String typed, String? step) {
    final text = TypedNumber.clean(typed);
    if (!TypedNumber.isPositive(text)) return Strings.positiveNumber;
    return step != null && !TypedNumber.isMultipleOf(text, step) ? Strings.multipleOf(step) : null;
  }

  /// Only what differs is sent; the rest of the order stays as it is.
  static String? _changed(TextEditingController field, String? was) {
    final text = TypedNumber.clean(field.text);
    return was == null || text == was ? null : text;
  }

  Future<void> _send(api.OrderReplace change) async {
    final next = await _submission.send((
      change.quantity,
      change.limitPrice,
      change.stopPrice,
    ), (key) => widget.session.backend.replaceOrder(widget.order.orderId, change, key: key));
    if (mounted && next != null) Navigator.of(context).pop(next.orderId);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.changeOrder),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: InstrumentBuilder(
        backend: widget.session.backend,
        id: _intent.instrumentId,
        builder: (context, rules) => ListenableBuilder(
          listenable: Listenable.merge([_submission, _quantity, _limit, _stop]),
          builder: (context, _) {
            final quantityProblem = _problem(_quantity.text, rules?.lotSize);
            final limitProblem = _intent.limitPrice == null ? null : _problem(_limit.text, rules?.tickSize);
            final stopProblem = _intent.stopPrice == null ? null : _problem(_stop.text, rules?.tickSize);
            final change = api.OrderReplace(
              quantity: _changed(_quantity, _intent.quantity),
              limitPrice: _changed(_limit, _intent.limitPrice),
              stopPrice: _changed(_stop, _intent.stopPrice),
            );
            final unknown = _submission.failure?.isOutcomeUnknown ?? false;
            final valid =
                quantityProblem == null &&
                limitProblem == null &&
                stopProblem == null &&
                (change.quantity != null || change.limitPrice != null || change.stopPrice != null);
            Widget number(TextEditingController controller, String label, String? problem, [String? hint]) => Padding(
              padding: const EdgeInsets.only(top: 16),
              child: TextField(
                controller: controller,
                enabled: !_submission.busy && !unknown,
                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                decoration: InputDecoration(
                  labelText: label,
                  errorText: problem,
                  helperText: hint,
                  helperMaxLines: 2,
                  border: const OutlineInputBorder(),
                ),
              ),
            );
            return SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Text(Strings.changeOrderIntro),
                  number(
                    _quantity,
                    Strings.totalQuantity,
                    quantityProblem,
                    Strings.includesFilled(Strings.amount(widget.order.filledQuantity)),
                  ),
                  if (_intent.stopPrice != null) number(_stop, Strings.stopPrice, stopProblem),
                  if (_intent.limitPrice != null) number(_limit, Strings.limitPrice, limitProblem),
                  if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                  // The old order may already be cancelled and the new one placed.
                  if (unknown) const WarningNote(Strings.changeNotConfirmed),
                  const SizedBox(height: 16),
                  FilledButton(
                    onPressed: _submission.busy || unknown || !valid ? null : () => _send(change),
                    child: const Text(Strings.changeOrder),
                  ),
                  if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
                  TextButton(
                    onPressed: _submission.busy ? null : () => Navigator.of(context).pop(),
                    child: const Text(Strings.back),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    ),
  );
}
