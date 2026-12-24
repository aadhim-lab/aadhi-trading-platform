import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';

/// Whether the ledger's own books agree with a finished order: its fills, the position, the cash.
class OrderBooksCard extends StatefulWidget {
  const OrderBooksCard({super.key, required this.session, required this.order});

  final SessionController session;
  final api.Order order;

  @override
  State<OrderBooksCard> createState() => _OrderBooksCardState();
}

class _OrderBooksCardState extends State<OrderBooksCard> {
  late final _result = Loader(
    widget.session,
    () => widget.session.forAccount(
      () => widget.session.backend.orderReconciliation(widget.order.accountId, widget.order.orderId),
    ),
  );

  /// The ledger compares an order moments after it finished. An order it never compares is
  /// asked about only a few times.
  int _asksLeft = 5;
  late final ForegroundTimer _follow;

  bool get _waiting => _result.value == null || _result.value!.$1 == null;

  @override
  void initState() {
    super.initState();
    _result.load();
    _follow = ForegroundTimer(const Duration(seconds: 3), () {
      if (_asksLeft == 0 || _result.loading || !_waiting) return;
      _asksLeft--;
      _result.load();
    });
  }

  @override
  void dispose() {
    _follow.dispose();
    _result.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _result,
    builder: (context, _) {
      // An order that never traded may have nothing to compare, so only a filled one is said to wait.
      if (_waiting && widget.order.state != api.OrderState.FILLED) return const SizedBox.shrink();
      return LoaderCard<api.OrderReconciliation?>(
        title: Strings.books,
        loader: _result,
        simulated: _result.value?.$1?.simulated ?? false,
        builder: (context, result) =>
            result == null ? const Text(Strings.booksNotCompared) : _comparison(context, result),
      );
    },
  );

  Widget _comparison(BuildContext context, api.OrderReconciliation result) {
    final colors = SemanticColors.of(context);
    final agree = result.status == api.OrderReconciliationStatusEnum.RECONCILED;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: StatusChip(
            agree ? Strings.ledgerAgrees : Strings.ledgerDiffers,
            color: agree ? colors.positive : colors.warning,
          ),
        ),
        for (final check in result.checks) ...[
          ValueRow(Strings.bookCheck(check.name), check.agrees ? Strings.agrees : Strings.differs),
          if (!check.agrees) ...[
            Text(Strings.expectedAndFound(check.expected, check.found)),
            if (check.detail != null) Text(check.detail!),
          ],
        ],
        if (!agree) const WarningNote(Strings.booksNotAdjusted),
        Text(Strings.comparedAt(result.reconciledAt), style: Theme.of(context).textTheme.bodySmall),
      ],
    );
  }
}
