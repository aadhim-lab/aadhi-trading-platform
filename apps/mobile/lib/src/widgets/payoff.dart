import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import 'form_parts.dart';
import 'loader_card.dart';

/// What one bought lot of a future or an option comes to at its end, for several end prices.
///
/// The server works every figure out. Nothing is shown for another kind of instrument, or
/// when the server is from before this.
class PayoffCard extends StatefulWidget {
  const PayoffCard({super.key, required this.session, required this.instrument, this.refresh = 0});

  final SessionController session;
  final api.Instrument instrument;

  /// Raised by the page to read the figures again.
  final int refresh;

  static bool appliesTo(api.Instrument i) =>
      i.status == api.InstrumentStatusEnum.ACTIVE &&
      (i.assetClass == api.AssetClass.FUTURE || i.assetClass == api.AssetClass.OPTION);

  @override
  State<PayoffCard> createState() => _PayoffCardState();
}

class _PayoffCardState extends State<PayoffCard> {
  late final _payoff = Loader(
    widget.session,
    () => widget.session.backend.contractPayoff(widget.instrument.instrumentId),
  );

  @override
  void initState() {
    super.initState();
    _payoff.load();
  }

  @override
  void didUpdateWidget(PayoffCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.refresh != widget.refresh) _payoff.load();
  }

  @override
  void dispose() {
    _payoff.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _payoff,
    builder: (context, _) {
      final value = _payoff.value;
      if (value != null && value.$1 == null) return const SizedBox.shrink();
      return LoaderCard<api.ContractPayoff?>(
        title: Strings.payoffTitle,
        simulated: value?.$1?.simulated ?? false,
        loader: _payoff,
        builder: (context, payoff) => payoff == null ? const SizedBox.shrink() : _figures(context, payoff),
      );
    },
  );

  Widget _figures(BuildContext context, api.ContractPayoff payoff) {
    final (units, price, now, loss) = (payoff.units, payoff.price, payoff.underlyingPrice, payoff.largestLoss);
    if (units == null || price == null || now == null || loss == null || payoff.points.isEmpty) {
      return const Text(Strings.payoffNoPrice);
    }
    final theme = Theme.of(context);
    final even = payoff.breakEven;
    final asOf = payoff.priceAsOf;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(Strings.payoffOf(units, price, asOf == null ? null : Strings.moment(asOf))),
        ValueRow(Strings.underlyingNow, Strings.amount(now, payoff.currency)),
        ValueRow(Strings.payoffLargestLoss, Strings.money(loss)),
        Text(Strings.payoffLossHint(widget.instrument.assetClass), style: theme.textTheme.bodySmall),
        ValueRow(Strings.evenAt, even == null ? Strings.noEndPrice : Strings.amount(even, payoff.currency)),
        if (even == null) Text(Strings.neverEven, style: theme.textTheme.bodySmall),
        const SizedBox(height: 8),
        if (payoff.points.length > 1)
          _PayoffChart(points: payoff.points, even: even, now: now, symbol: widget.instrument.symbol),
        const SizedBox(height: 8),
        for (final point in payoff.points) _point(theme, point, now: now, even: even),
        const SizedBox(height: 8),
        Text(Strings.payoffNote, style: theme.textTheme.bodySmall),
        SharingNotice(payoff.sharingNotice),
      ],
    );
  }

  Widget _point(ThemeData theme, api.PayoffPoint point, {required String now, required String? even}) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: MergeSemantics(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            [
              Strings.endsAt(point.underlyingPrice),
              if (point.underlyingPrice == now) Strings.payoffNow else Strings.awayFromNow(point.changePct),
              if (point.underlyingPrice == even) Strings.payoffEven,
            ].join(' · '),
            style: const TextStyle(fontWeight: FontWeight.w600),
          ),
          Text(Strings.payoffResult(Strings.signedMoney(point.result).$1, Strings.money(point.worth))),
        ],
      ),
    ),
  );
}

/// The list as a line. Amounts become ordinary numbers only to find a screen position.
class _PayoffChart extends StatelessWidget {
  const _PayoffChart({required this.points, required this.even, required this.now, required this.symbol});

  final List<api.PayoffPoint> points;
  final String? even;
  final String now;
  final String symbol;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final (first, last) = (points.first.underlyingPrice, points.last.underlyingPrice);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Semantics(
          container: true,
          image: true,
          label: Strings.payoffChart(symbol, first, last),
          child: LayoutBuilder(
            builder: (context, box) => CustomPaint(
              size: Size(box.maxWidth, 160),
              painter: _PayoffPainter(
                points: [
                  for (final p in points) Offset(double.parse(p.underlyingPrice), double.parse(p.result.amount)),
                ],
                even: even == null ? null : double.parse(even!),
                now: double.parse(now),
                line: theme.colorScheme.primary,
                grey: theme.colorScheme.onSurfaceVariant,
              ),
            ),
          ),
        ),
        ExcludeSemantics(
          child: Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(first, style: theme.textTheme.bodySmall),
              Text(last, style: theme.textTheme.bodySmall),
            ],
          ),
        ),
        Text(Strings.payoffKey(even: even != null), style: theme.textTheme.bodySmall),
      ],
    );
  }
}

class _PayoffPainter extends CustomPainter {
  const _PayoffPainter({
    required this.points,
    required this.even,
    required this.now,
    required this.line,
    required this.grey,
  });

  /// End price across, result up.
  final List<Offset> points;
  final double? even;
  final double now;
  final Color line;
  final Color grey;

  @override
  void paint(Canvas canvas, Size size) {
    const pad = 6.0;
    final (left, right) = (points.first.dx, points.last.dx);
    final low = points.map((p) => p.dy).fold(0.0, min);
    final high = points.map((p) => p.dy).fold(0.0, max);
    final across = right == left ? 1.0 : right - left;
    final up = high == low ? 1.0 : high - low;
    double x(double price) => pad + (price - left) / across * (size.width - 2 * pad);
    double y(double result) => pad + (high - result) / up * (size.height - 2 * pad);
    Paint stroke(Color color, double width) => Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = width
      ..strokeJoin = StrokeJoin.round;

    for (var at = pad; at < size.width - pad; at += 10) {
      canvas.drawLine(Offset(at, y(0)), Offset(min(at + 6, size.width - pad), y(0)), stroke(grey, 1));
    }
    canvas.drawLine(Offset(x(now), pad), Offset(x(now), size.height - pad), stroke(grey, 1));
    canvas.drawPath(Path()..addPolygon([for (final p in points) Offset(x(p.dx), y(p.dy))], false), stroke(line, 2));
    if (even case final price?) canvas.drawCircle(Offset(x(price), y(0)), 4, Paint()..color = line);
  }

  @override
  bool shouldRepaint(_PayoffPainter old) => true;
}
