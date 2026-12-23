import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;
import 'package:material_ui/material_ui.dart';

import '../brand/app_theme.dart';
import '../strings.dart';

/// Prices over time as candles.
///
/// Prices become ordinary numbers only to find a screen position. Every figure a person reads
/// is the exact text the server sent. Direction is shown by shape as well as colour: a rising
/// candle is hollow, a falling one is filled.
class CandleChart extends StatefulWidget {
  const CandleChart({super.key, required this.candles, required this.symbol});

  /// Oldest first, and never empty.
  final List<api.Candle> candles;
  final String symbol;

  @override
  State<CandleChart> createState() => _CandleChartState();
}

class _CandleChartState extends State<CandleChart> {
  late List<_Placed> _placed;
  int? _active;

  @override
  void initState() {
    super.initState();
    _place();
  }

  @override
  void didUpdateWidget(CandleChart oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (identical(oldWidget.candles, widget.candles)) return;
    _place();
    // Newer candles move the older ones along; stay on the candle being read.
    if (_active case final at?) {
      final reading = oldWidget.candles[at].start;
      final now = widget.candles.indexWhere((candle) => candle.start == reading);
      _active = now < 0 ? null : now;
    }
  }

  void _place() => _placed = [for (final candle in widget.candles) _Placed(candle)];

  int get _last => widget.candles.length - 1;

  void _show(int index) => setState(() => _active = index.clamp(0, _last));

  void _touch(double x, double width) => _show((x / width * widget.candles.length).floor());

  static String _direction(_Placed candle) => candle.rising ? Strings.candleUp : Strings.candleDown;

  String _spoken(int index) {
    final candle = widget.candles[index];
    return Strings.candleSpoken(
      Strings.moment(candle.start),
      open: candle.open,
      high: candle.high,
      low: candle.low,
      close: candle.close,
      direction: _direction(_placed[index]),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    final candles = widget.candles;
    final at = _active ?? _last;
    final shown = candles[at];
    final lowest = _placed.reduce((a, b) => b.low < a.low ? b : a).candle.low;
    final highest = _placed.reduce((a, b) => b.high > a.high ? b : a).candle.high;
    final muted = theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant);
    Widget figure(String label, String value) => Text.rich(
      TextSpan(
        text: '$label ',
        style: muted,
        children: [
          TextSpan(
            text: Strings.amount(value),
            style: TextStyle(
              color: theme.colorScheme.onSurface,
              fontWeight: FontWeight.w600,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text('${Strings.moment(shown.start)} · ${_direction(_placed[at])}', style: muted),
        const SizedBox(height: 4),
        Wrap(
          spacing: 16,
          runSpacing: 4,
          children: [
            figure(Strings.candleOpen, shown.open),
            figure(Strings.candleHigh, shown.high),
            figure(Strings.candleLow, shown.low),
            figure(Strings.candleClose, shown.close),
            figure(Strings.volume, shown.volume),
          ],
        ),
        const SizedBox(height: 8),
        LayoutBuilder(
          builder: (context, box) => Semantics(
            container: true,
            label: Strings.priceHistoryOf(widget.symbol, candles.length),
            value: _spoken(at),
            increasedValue: at < _last ? _spoken(at + 1) : null,
            decreasedValue: at > 0 ? _spoken(at - 1) : null,
            onIncrease: at < _last ? () => _show(at + 1) : null,
            onDecrease: at > 0 ? () => _show(at - 1) : null,
            // A sideways drag reads the chart; an up-and-down one still scrolls the page.
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTapDown: (touch) => _touch(touch.localPosition.dx, box.maxWidth),
              onHorizontalDragUpdate: (touch) => _touch(touch.localPosition.dx, box.maxWidth),
              child: CustomPaint(
                size: Size(box.maxWidth, 220),
                painter: _CandlePainter(
                  candles: _placed,
                  active: _active,
                  up: colors.positive,
                  down: colors.negative,
                  highlight: theme.colorScheme.onSurface.withValues(alpha: 0.1),
                  rule: theme.colorScheme.outlineVariant,
                ),
              ),
            ),
          ),
        ),
        const SizedBox(height: 8),
        Wrap(
          alignment: WrapAlignment.spaceBetween,
          spacing: 16,
          children: [figure(Strings.lowestShown, lowest), figure(Strings.highestShown, highest)],
        ),
      ],
    );
  }
}

/// A candle with its prices as numbers, for drawing only.
class _Placed {
  _Placed(this.candle)
    : open = double.parse(candle.open),
      high = double.parse(candle.high),
      low = double.parse(candle.low),
      close = double.parse(candle.close),
      rising = Decimal.parse(candle.close).compareTo(Decimal.parse(candle.open)) >= 0;

  final api.Candle candle;
  final double open;
  final double high;
  final double low;
  final double close;
  final bool rising;
}

class _CandlePainter extends CustomPainter {
  const _CandlePainter({
    required this.candles,
    required this.active,
    required this.up,
    required this.down,
    required this.highlight,
    required this.rule,
  });

  final List<_Placed> candles;
  final int? active;
  final Color up;
  final Color down;
  final Color highlight;
  final Color rule;

  @override
  void paint(Canvas canvas, Size size) {
    const pad = 6.0;
    final low = candles.map((candle) => candle.low).reduce(min);
    final high = candles.map((candle) => candle.high).reduce(max);
    final span = high == low ? 1.0 : high - low;
    final step = size.width / candles.length;
    // One candle alone would otherwise fill the whole width.
    final body = (step * 0.64).clamp(1.0, 24.0);
    double y(double price) => pad + (high - price) / span * (size.height - 2 * pad);

    final line = Paint()..color = rule;
    for (final price in [high, candles.last.close, low]) {
      canvas.drawLine(Offset(0, y(price)), Offset(size.width, y(price)), line);
    }
    if (active case final at?) {
      canvas.drawRect(Rect.fromLTWH(at * step, 0, step, size.height), Paint()..color = highlight);
    }
    for (final (index, candle) in candles.indexed) {
      final center = (index + 0.5) * step;
      final top = y(max(candle.open, candle.close));
      final bottom = max(y(min(candle.open, candle.close)), top + 1);
      final paint = Paint()
        ..color = candle.rising ? up : down
        ..style = candle.rising ? PaintingStyle.stroke : PaintingStyle.fill;
      // The wicks stop at the body, so that a hollow candle stays hollow.
      canvas.drawLine(Offset(center, y(candle.high)), Offset(center, top), paint);
      canvas.drawLine(Offset(center, bottom), Offset(center, max(y(candle.low), bottom)), paint);
      canvas.drawRect(Rect.fromLTRB(center - body / 2, top, center + body / 2, bottom), paint);
    }
  }

  @override
  bool shouldRepaint(_CandlePainter old) =>
      !identical(old.candles, candles) ||
      old.active != active ||
      old.up != up ||
      old.down != down ||
      old.highlight != highlight ||
      old.rule != rule;
}
