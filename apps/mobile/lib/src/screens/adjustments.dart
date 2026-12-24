import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';

/// What splits, bonus shares and dividends did to the account, as the ledger booked them.
class AdjustmentsCard extends StatefulWidget {
  const AdjustmentsCard({
    super.key,
    required this.session,
    required this.accountId,
    required this.imported,
    this.refresh = 0,
  });

  final SessionController session;
  final String accountId;

  /// The account holds a person's own trade files, which do not list splits or dividends.
  final bool imported;

  /// The positions are read again when this changes.
  final int refresh;

  @override
  State<AdjustmentsCard> createState() => _AdjustmentsCardState();
}

class _AdjustmentsCardState extends State<AdjustmentsCard> {
  // An instrument sold since then still paid its dividends, so closed positions count too.
  late final _positions = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.everyPosition(widget.accountId)),
  );

  @override
  void initState() {
    super.initState();
    _positions.load();
  }

  @override
  void didUpdateWidget(AdjustmentsCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.refresh != oldWidget.refresh) _positions.load();
  }

  @override
  void dispose() {
    _positions.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _positions,
    builder: (context, _) {
      final all = _positions.value?.$1 ?? const <api.Position>[];
      final adjusted = [
        for (final p in all)
          if (p.adjustments.isNotEmpty) p,
      ];
      final recordable = widget.imported && all.isNotEmpty;
      if (_positions.failure == null && !recordable && adjusted.isEmpty) return const SizedBox.shrink();
      return LoaderCard<List<api.Position>>(
        title: Strings.corporateActions,
        loader: _positions,
        builder: (context, _) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (recordable) const Text(Strings.adjustmentsImported),
            if (adjusted.isEmpty)
              const Padding(padding: EdgeInsets.only(top: 8), child: Text(Strings.noAdjustments))
            else
              for (final position in adjusted) _row(context, position),
          ],
        ),
      );
    },
  );

  Widget _row(BuildContext context, api.Position position) {
    final dividends = position.dividends;
    final total = dividends == null ? null : Strings.dividendCash(dividends);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Flexible(
                child: InstrumentBuilder(
                  backend: widget.session.backend,
                  id: position.instrumentId,
                  builder: (context, instrument) => Text(
                    instrument?.symbol ?? position.instrumentId,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                ),
              ),
              if (position.simulated) ...[const SizedBox(width: 8), const SimulatedBadge()],
            ],
          ),
          if (total != null) Text('${Strings.dividendsBeforeTax}: $total'),
          // Newest first: the server lists the oldest first.
          for (final adjustment in position.adjustments.reversed)
            Padding(padding: const EdgeInsets.only(top: 4), child: Text(Strings.adjustment(adjustment))),
        ],
      ),
    );
  }
}
