import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../strings.dart';

/// Account value over a backtest, against buying and holding the same instruments.
///
/// Amounts become ordinary numbers only to find a screen position. Every figure a person
/// reads is the exact text the server sent. The baseline is dashed as well as grey, so the
/// two lines can be told apart without colour.
class EquityChart extends StatefulWidget {
  const EquityChart({super.key, required this.points, required this.currency});

  final List<api.EquityPoint> points;
  final String currency;

  @override
  State<EquityChart> createState() => _EquityChartState();
}

class _EquityChartState extends State<EquityChart> {
  late List<double> _equity;
  late List<double?> _baseline;
  int? _active;

  @override
  void initState() {
    super.initState();
    _place();
  }

  @override
  void didUpdateWidget(EquityChart oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.points, widget.points)) {
      _place();
      _active = null;
    }
  }

  void _place() {
    _equity = [for (final point in widget.points) double.parse(point.equity)];
    _baseline = [for (final point in widget.points) double.tryParse(point.benchmarkEquity ?? '')];
  }

  void _touch(double x, double width) {
    final last = widget.points.length - 1;
    setState(() => _active = (x / width * last).round().clamp(0, last));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final points = widget.points;
    final shown = points[_active ?? points.length - 1];
    final hasBaseline = _baseline.any((value) => value != null);
    final grey = theme.colorScheme.onSurfaceVariant;
    Widget key(String name, String value, {required bool dashed}) => Row(
      children: [
        CustomPaint(
          size: const Size(20, 4),
          painter: _KeyPainter(dashed ? grey : theme.colorScheme.primary, dashed: dashed),
        ),
        const SizedBox(width: 8),
        Expanded(child: Text('$name $value')),
      ],
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(Strings.moment(shown.at), style: theme.textTheme.bodySmall),
        key(Strings.thisStrategy, Strings.amount(shown.equity, widget.currency), dashed: false),
        if (hasBaseline)
          key(
            Strings.buyAndHold,
            shown.benchmarkEquity == null
                ? Strings.unknownAmount
                : Strings.amount(shown.benchmarkEquity, widget.currency),
            dashed: true,
          ),
        const SizedBox(height: 8),
        LayoutBuilder(
          builder: (context, box) => Semantics(
            container: true,
            image: true,
            label: Strings.chartLabel(
              Strings.day(points.first.at),
              Strings.day(points.last.at),
              Strings.amount(points.last.equity, widget.currency),
            ),
            // A sideways drag reads the chart; an up-and-down one still scrolls the page.
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTapDown: (touch) => _touch(touch.localPosition.dx, box.maxWidth),
              onHorizontalDragUpdate: (touch) => _touch(touch.localPosition.dx, box.maxWidth),
              child: CustomPaint(
                size: Size(box.maxWidth, 200),
                painter: _CurvePainter(
                  equity: _equity,
                  baseline: _baseline,
                  active: _active,
                  line: theme.colorScheme.primary,
                  grey: grey,
                  rule: theme.colorScheme.outlineVariant,
                ),
              ),
            ),
          ),
        ),
        const SizedBox(height: 4),
        Row(
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Text(Strings.day(points.first.at), style: theme.textTheme.bodySmall),
            Text(Strings.day(points.last.at), style: theme.textTheme.bodySmall),
          ],
        ),
      ],
    );
  }
}

void _dashedLine(Canvas canvas, Offset from, Offset to, Paint paint) {
  final length = (to - from).distance;
  if (length == 0) return;
  final step = (to - from) / length;
  for (var at = 0.0; at < length; at += 8) {
    canvas.drawLine(from + step * at, from + step * min(at + 5, length), paint);
  }
}

class _KeyPainter extends CustomPainter {
  const _KeyPainter(this.color, {required this.dashed});

  final Color color;
  final bool dashed;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..strokeWidth = 2;
    final from = Offset(0, size.height / 2);
    final to = Offset(size.width, size.height / 2);
    dashed ? _dashedLine(canvas, from, to, paint) : canvas.drawLine(from, to, paint);
  }

  @override
  bool shouldRepaint(_KeyPainter old) => old.color != color || old.dashed != dashed;
}

class _CurvePainter extends CustomPainter {
  const _CurvePainter({
    required this.equity,
    required this.baseline,
    required this.active,
    required this.line,
    required this.grey,
    required this.rule,
  });

  final List<double> equity;
  final List<double?> baseline;
  final int? active;
  final Color line;
  final Color grey;
  final Color rule;

  @override
  void paint(Canvas canvas, Size size) {
    const pad = 4.0;
    final all = [...equity, ...baseline.nonNulls];
    final low = all.reduce(min);
    final high = all.reduce(max);
    final span = high == low ? 1.0 : high - low;
    double x(int index) => index / (equity.length - 1) * size.width;
    double y(double value) => pad + (high - value) / span * (size.height - 2 * pad);
    Path path(List<double?> values) {
      final path = Path();
      var drawing = false;
      for (final (index, value) in values.indexed) {
        if (value == null) {
          drawing = false;
        } else if (drawing) {
          path.lineTo(x(index), y(value));
        } else {
          path.moveTo(x(index), y(value));
          drawing = true;
        }
      }
      return path;
    }

    Paint stroke(Color color, double width) => Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = width
      ..strokeJoin = StrokeJoin.round;

    canvas.drawLine(Offset(0, y(equity.first)), Offset(size.width, y(equity.first)), stroke(rule, 1));
    if (active case final at?) canvas.drawLine(Offset(x(at), 0), Offset(x(at), size.height), stroke(grey, 1));
    for (final part in path(baseline).computeMetrics()) {
      for (var at = 0.0; at < part.length; at += 9) {
        canvas.drawPath(part.extractPath(at, min(at + 5, part.length)), stroke(grey, 1.5));
      }
    }
    canvas.drawPath(path(equity), stroke(line, 2));
  }

  @override
  bool shouldRepaint(_CurvePainter old) =>
      !identical(old.equity, equity) ||
      !identical(old.baseline, baseline) ||
      old.active != active ||
      old.line != line ||
      old.grey != grey ||
      old.rule != rule;
}
