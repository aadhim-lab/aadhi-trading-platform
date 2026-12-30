import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'bots.dart' show openGuidedStart;
import 'new_account.dart';
import 'order_ticket.dart';
import 'orders.dart';
import 'rebalance.dart';

/// Paper orders: place one, and see every one, including those that were refused.
class TradeSection extends StatefulWidget {
  const TradeSection({
    super.key,
    required this.session,
    required this.desk,
    required this.active,
    required this.onOpenRisk,
  });

  final SessionController session;
  final OrderDesk desk;

  /// True while this is the section on screen.
  final bool active;
  final VoidCallback onOpenRisk;

  @override
  State<TradeSection> createState() => TradeSectionState();
}

class TradeSectionState extends State<TradeSection> {
  late final _accounts = Loader(widget.session, () async {
    final all = await widget.session.backend.allAccounts();
    return [
      for (final a in all)
        if (a.kind == api.AccountKind.PAPER && a.status == api.AccountStatusEnum.ACTIVE) a,
    ];
  });
  GlobalKey<_AccountTradeState> _account = GlobalKey();
  String? _accountId;

  @override
  void initState() {
    super.initState();
    if (widget.active) _accounts.load();
  }

  @override
  void didUpdateWidget(TradeSection oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.active && !oldWidget.active) refresh();
  }

  @override
  void dispose() {
    _accounts.dispose();
    super.dispose();
  }

  Future<void> refresh() => Future.wait([_accounts.load(), ?_account.currentState?.refresh()]);

  Future<void> _newAccount() async {
    final account = await openNewPaperAccount(context, widget.session);
    if (mounted && account != null) await refresh();
  }

  /// Opens a ticket for an instrument chosen elsewhere, unless no order can be placed; the
  /// section then says why.
  Future<void> newOrder(String instrumentId) async {
    await refresh();
    await WidgetsBinding.instance.endOfFrame;
    if (!mounted) return;
    final account = _account.currentState;
    if (account == null) return;
    await account.ready;
    if (mounted && account.mounted) await account.openTicket(instrumentId: instrumentId);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _accounts,
    builder: (context, _) {
      final accounts = _accounts.value?.$1 ?? const <api.Account>[];
      final account = accounts.where((a) => a.accountId == _accountId).firstOrNull ?? accounts.firstOrNull;
      return RefreshIndicator(
        onRefresh: refresh,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (_accounts.failure != null)
                FailureView(failure: _accounts.failure!, onRetry: _accounts.load, compact: accounts.isNotEmpty),
              if (_accounts.value == null && _accounts.loading) const LinearProgressIndicator(minHeight: 2),
              if (_accounts.value != null && accounts.isEmpty) ...[
                const SizedBox(height: 48),
                Text(
                  Strings.noPaperAccount,
                  style: Theme.of(context).textTheme.titleMedium,
                  textAlign: TextAlign.center,
                ),
                const Text(Strings.noPaperAccountDetail, textAlign: TextAlign.center),
                if (widget.session.me?.canOpenAccounts ?? false) ...[
                  const SizedBox(height: 16),
                  FilledButton(
                    onPressed: () async {
                      await openGuidedStart(context, widget.session);
                      if (mounted) await refresh();
                    },
                    child: const Text(Strings.startWithTwoQuestions),
                  ),
                  const SizedBox(height: 8),
                  OutlinedButton(onPressed: _newAccount, child: const Text(Strings.newPaperAccount)),
                ],
              ],
              if (accounts.length > 1)
                Padding(
                  padding: const EdgeInsets.only(bottom: 16),
                  child: DropdownButtonFormField<String>(
                    key: ValueKey(accounts.length),
                    initialValue: account!.accountId,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: Strings.account,
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    items: [for (final a in accounts) DropdownMenuItem(value: a.accountId, child: Text(a.name))],
                    onChanged: (id) => setState(() {
                      _accountId = id;
                      _account = GlobalKey(); // orders of one account never show under another's name
                    }),
                  ),
                ),
              if (account != null)
                _AccountTrade(
                  key: _account,
                  session: widget.session,
                  flow: widget.desk.of(account.accountId),
                  account: account,
                  active: widget.active,
                  onOpenRisk: widget.onOpenRisk,
                ),
            ],
          ),
        ),
      );
    },
  );
}

class _AccountTrade extends StatefulWidget {
  const _AccountTrade({
    super.key,
    required this.session,
    required this.flow,
    required this.account,
    required this.active,
    required this.onOpenRisk,
  });

  final SessionController session;
  final OrderFlow flow;
  final api.Account account;
  final bool active;
  final VoidCallback onOpenRisk;

  @override
  State<_AccountTrade> createState() => _AccountTradeState();
}

class _AccountTradeState extends State<_AccountTrade> {
  static const _page = 25;

  api.OrderState? _state;
  int _limit = _page;
  late final _orders = Loader(
    widget.session,
    () => widget.session.forAccount(
      () => widget.session.backend.orders(widget.account.accountId, state: _state, limit: _limit),
    ),
  );
  late final _halts = Loader(widget.session, widget.session.backend.allHalts);
  late final _policy = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.riskPolicy(widget.account.accountId)),
  );
  late final ForegroundTimer _follow;
  late final List<VoidCallback> _stopListening;

  /// Completes when what is needed to say why no order can be placed has been read.
  late Future<void> ready;

  @override
  void initState() {
    super.initState();
    refresh();
    widget.session.backend.haltAttempts.addListener(refresh);
    _follow = ForegroundTimer(const Duration(seconds: 5), () {
      final open = _orders.value?.$1.items.any((o) => o.state.isOpen) ?? false;
      if (_showing && open && !_orders.loading) _orders.load();
    }, live: widget.session.live);
    final live = widget.session.live;
    _stopListening = [
      live.listen({api.StreamTopic.orders}, accountId: widget.account.accountId, () {
        if (_showing) _orders.load();
      }),
      // Whether orders are taken at all is shown even when another section is in front.
      live.listen({api.StreamTopic.risk}, accountId: widget.account.accountId, () {
        _halts.load();
        _policy.load();
      }),
    ];
  }

  /// Not while an order is open on top or another section is shown: it is read again on the way back.
  bool get _showing => widget.active && (ModalRoute.of(context)?.isCurrent ?? true);

  @override
  void dispose() {
    for (final stop in _stopListening) {
      stop();
    }
    _follow.dispose();
    widget.session.backend.haltAttempts.removeListener(refresh);
    _orders.dispose();
    _halts.dispose();
    _policy.dispose();
    super.dispose();
  }

  Future<void> refresh() {
    ready = Future.wait([_halts.load(), _policy.load()]);
    return Future.wait([ready, _orders.load()]);
  }

  /// Why no order can be placed, when that is already known. The server decides either way.
  (String, bool)? get _refusal {
    if (!(widget.session.me?.canTrade ?? false)) return (Strings.roleCannotTrade, false);
    final halt = (_halts.value?.$1 ?? const <api.Halt>[]).where((h) {
      final here = h.scope == api.HaltScope.ACCOUNT && h.scopeId == widget.account.accountId;
      final wider = h.scope == api.HaltScope.PLATFORM || h.scope == api.HaltScope.TENANT;
      return h.status == api.HaltStatusEnum.ACTIVE && (here || wider);
    }).firstOrNull;
    if (halt != null) return (Strings.tradingStopped(halt.reason), true);
    if (_policy.value != null && _policy.value!.$1 == null) {
      return ('${Strings.noLimits} ${Strings.noLimitsDetail}', true);
    }
    return null;
  }

  Future<void> openTicket({String? instrumentId}) async {
    if (_refusal != null && widget.flow.unconfirmed == null) return;
    await _open(
      OrderTicketScreen(
        session: widget.session,
        flow: widget.flow,
        account: widget.account,
        instrumentId: instrumentId,
      ),
    );
  }

  Future<void> _open(Widget screen) async {
    await Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));
    if (mounted) await refresh();
  }

  void _show({api.OrderState? state, int limit = _page}) {
    setState(() {
      _state = state;
      _limit = limit;
    });
    _orders.load();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([_halts, _policy, widget.flow, widget.session]),
    builder: (context, _) {
      final refusal = _refusal;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (widget.flow.unconfirmed != null) ...[
            const WarningNote(Strings.noAnswer),
            FilledButton(onPressed: openTicket, child: const Text(Strings.checkOrder)),
          ] else if (refusal != null) ...[
            WarningNote(refusal.$1),
            if (refusal.$2) OutlinedButton(onPressed: widget.onOpenRisk, child: const Text(Strings.openRisk)),
          ] else ...[
            FilledButton.icon(onPressed: openTicket, icon: const Icon(Icons.add), label: const Text(Strings.newOrder)),
            TextButton(
              onPressed: () =>
                  _open(RebalanceScreen(session: widget.session, flow: widget.flow, account: widget.account)),
              child: const Text(Strings.rebalance),
            ),
          ],
          LoaderCard<api.OrderPage>(
            title: Strings.orders,
            simulated: widget.account.simulated,
            loader: _orders,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                DropdownButtonFormField<api.OrderState?>(
                  initialValue: _state,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: Strings.show,
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                  items: [
                    const DropdownMenuItem(child: Text(Strings.allOrders)),
                    for (final state in api.OrderState.values)
                      DropdownMenuItem(value: state, child: Text(Strings.orderState(state))),
                  ],
                  onChanged: (state) => _show(state: state),
                ),
                const SizedBox(height: 8),
                if (page.items.isEmpty) ...[
                  Text(
                    _state == null ? Strings.noOrders : Strings.noOrdersInState,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                  const Text(Strings.everyOrderAppears),
                ],
                for (final notice in {for (final o in page.items) ?o.sharingNotice}) SharingNotice(notice),
                for (final order in page.items)
                  _OrderTile(
                    session: widget.session,
                    order: order,
                    onTap: () => _open(OrderScreen(session: widget.session, orderId: order.orderId)),
                  ),
                if (page.nextCursor != null && _limit < 500)
                  TextButton(
                    onPressed: _orders.loading ? null : () => _show(state: _state, limit: _limit + _page),
                    child: const Text(Strings.loadMore),
                  ),
              ],
            ),
          ),
        ],
      );
    },
  );
}

class _OrderTile extends StatelessWidget {
  const _OrderTile({required this.session, required this.order, required this.onTap});

  final SessionController session;
  final api.Order order;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final intent = order.intent;
    return ListTile(
      contentPadding: EdgeInsets.zero,
      onTap: onTap,
      title: InstrumentBuilder(
        backend: session.backend,
        id: intent.instrumentId,
        builder: (context, instrument) => Text(
          '${Strings.side(intent.side)} ${Strings.amount(intent.quantity)} ${instrument?.symbol ?? intent.instrumentId}',
        ),
      ),
      subtitle: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            [
              Strings.orderType(intent.type),
              Strings.filledOf(Strings.amount(order.filledQuantity), Strings.amount(intent.quantity)),
              if (order.averageFillPrice != null) Strings.money(order.averageFillPrice),
            ].join(' · '),
          ),
          Text(Strings.moment(order.createdAt)),
          const SizedBox(height: 4),
          OrderStateChip(order.state),
        ],
      ),
      trailing: const Icon(Icons.chevron_right),
    );
  }
}
