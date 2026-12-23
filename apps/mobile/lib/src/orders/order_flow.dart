import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal, Rounding;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import '../session/session_controller.dart';

/// What the person wants to trade, exactly as typed. Two equal sets of terms are the same
/// order until it has been placed or refused.
typedef OrderTerms = ({
  String instrumentId,
  api.Side side,
  api.OrderType type,
  String quantity,
  String? limitPrice,
  String? stopPrice,
  api.TimeInForce timeInForce,
});

extension OrderTypePrices on api.OrderType {
  bool get hasLimit => this == api.OrderType.LIMIT || this == api.OrderType.STOP_LIMIT;
  bool get hasStop => this == api.OrderType.STOP || this == api.OrderType.STOP_LIMIT;
}

extension OrderProgress on api.OrderState {
  /// It can still fill, or its outcome is not yet known.
  bool get isOpen => switch (this) {
    api.OrderState.CREATED ||
    api.OrderState.APPROVED ||
    api.OrderState.SUBMITTING ||
    api.OrderState.ACKNOWLEDGED ||
    api.OrderState.WORKING ||
    api.OrderState.PARTIALLY_FILLED ||
    api.OrderState.CANCEL_PENDING ||
    api.OrderState.REPLACE_PENDING ||
    api.OrderState.UNKNOWN => true,
    api.OrderState.RISK_REJECTED ||
    api.OrderState.FILLED ||
    api.OrderState.CANCELED ||
    api.OrderState.REJECTED ||
    api.OrderState.EXPIRED => false,
  };

  bool get isChangeable =>
      this == api.OrderState.ACKNOWLEDGED || this == api.OrderState.WORKING || this == api.OrderState.PARTIALLY_FILLED;
}

/// Who may place, change and cancel orders. The order manager enforces this.
extension TradingAuthority on api.Me {
  /// The control service enforces this.
  bool get canOpenAccounts =>
      membership.roles.any(const {api.Role.RETAIL_TRADER, api.Role.PORTFOLIO_MANAGER, api.Role.TENANT_ADMIN}.contains);

  bool get canTrade => membership.roles.any(
    const {
      api.Role.RETAIL_TRADER,
      api.Role.PORTFOLIO_MANAGER,
      api.Role.TRADER_OPERATOR,
      api.Role.TENANT_ADMIN,
    }.contains,
  );
}

/// Numbers a person types. Checked and sent as exact text, never as a floating-point number.
abstract final class TypedNumber {
  static String clean(String typed) => typed.replaceAll(RegExp(r'[,\s]'), '');

  static bool isPositive(String text) {
    if (!RegExp(r'^(0|[1-9][0-9]*)(\.[0-9]+)?$').hasMatch(text)) return false;
    return !(Decimal.tryParse(text)?.isZero ?? true);
  }

  static bool isMultipleOf(String text, String step) {
    final value = Decimal.tryParse(text);
    final unit = Decimal.tryParse(step);
    if (value == null || unit == null || unit.isZero) return true; // the server decides
    return value.quantizeToStep(unit, Rounding.down) == value;
  }
}

/// Placing one order on one account: preview, confirm, and find out what happened.
///
/// An order whose answer was lost is never sent again as a new order. It stays here until
/// the order manager says whether it exists, and a repeat carries the same order ID.
class OrderFlow extends ChangeNotifier {
  OrderFlow(this.session, this.accountId);

  final SessionController session;
  final String accountId;

  final Map<OrderTerms, String> _orderIds = {};
  ({api.OrderRequest request, api.OrderPreview preview, DateTime at})? _review;
  api.OrderRequest? _unconfirmed;
  bool _absent = false;
  ApiFailure? _failure;
  bool _busy = false;
  bool _disposed = false;

  ({api.OrderRequest request, api.OrderPreview preview, DateTime at})? get review => _review;

  /// Sent, but no answer came back: it may or may not have been placed.
  api.OrderRequest? get unconfirmed => _unconfirmed;

  /// True once the order manager has said it has no record of [unconfirmed].
  bool get absent => _absent;
  ApiFailure? get failure => _failure;
  bool get busy => _busy;

  Backend get _backend => session.backend;

  /// Asks what the order would cost and whether risk would take it. Sends nothing.
  Future<void> preview(OrderTerms terms) => _look(
    api.OrderRequest(
      accountId: accountId,
      instrumentId: terms.instrumentId,
      side: terms.side,
      type: terms.type,
      quantity: terms.quantity,
      limitPrice: terms.limitPrice,
      stopPrice: terms.stopPrice,
      timeInForce: terms.timeInForce,
      clientOrderId: _orderIds.putIfAbsent(terms, Backend.newIdempotencyKey),
    ),
  );

  Future<void> previewAgain() async {
    if (_review case final review?) await _look(review.request);
  }

  Future<void> _look(api.OrderRequest request) => _run(() async {
    final preview = await session.forAccount(() => _backend.previewOrder(request));
    _review = (request: request, preview: preview, at: DateTime.now());
  });

  void leaveReview() {
    _review = null;
    _failure = null;
    _notify();
  }

  Future<api.Order?> place() async {
    final request = _review?.request;
    return request == null ? null : _send(request);
  }

  /// Only offered after the order manager said it has no record of the order.
  Future<api.Order?> sendAgain() async {
    final request = _unconfirmed;
    return request == null || !_absent ? null : _send(request);
  }

  Future<api.Order?> _send(api.OrderRequest request) async {
    api.Order? placed;
    await _run(() async {
      // Until an answer arrives this order counts as unconfirmed, whatever happens to the app.
      _unconfirmed = request;
      _absent = false;
      try {
        placed = await session.forAccount(() => _backend.submitOrder(request));
        _settled();
      } on ApiFailure catch (failure) {
        _review = null;
        // Refused outright: no order exists, so trying again is a new order. Anything else
        // says nothing about what happened.
        if (!_mayHavePlaced(failure)) _settled();
        rethrow;
      }
    });
    return placed;
  }

  static bool _mayHavePlaced(ApiFailure failure) =>
      failure.isOutcomeUnknown || failure.isUnauthenticated || failure.status == 408 || failure.status == 409;

  /// Looks for the unconfirmed order by the ID this phone gave it.
  Future<api.Order?> check() async {
    final request = _unconfirmed;
    if (request == null) return null;
    api.Order? found;
    await _run(() async {
      final orders = await session.forAccount(() => _backend.orders(accountId, limit: 200));
      found = orders.items.where((o) => o.intent.clientOrderId == request.clientOrderId).firstOrNull;
      if (found == null) {
        _absent = true;
      } else {
        _settled();
      }
    });
    return found;
  }

  void _settled() {
    _orderIds.clear();
    _review = null;
    _unconfirmed = null;
    _absent = false;
  }

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    _busy = true;
    _failure = null;
    _notify();
    try {
      await action();
    } on ApiFailure catch (failure) {
      _failure = failure;
      session.reportFailure(failure);
    } finally {
      _busy = false;
      _notify();
    }
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}

/// The order being placed on each account. Kept outside the screens, so an order without an
/// answer is still shown after the app was locked or another section was opened.
class OrderDesk {
  OrderDesk(this.session) {
    session.addListener(_sessionChanged);
  }

  final SessionController session;
  final Map<String, OrderFlow> _flows = {};

  OrderFlow of(String accountId) => _flows.putIfAbsent(accountId, () => OrderFlow(session, accountId));

  void _sessionChanged() {
    if (session.status == SessionStatus.signedOut) _clear();
  }

  void _clear() {
    for (final flow in _flows.values) {
      flow.dispose();
    }
    _flows.clear();
  }

  void dispose() {
    session.removeListener(_sessionChanged);
    _clear();
  }
}
