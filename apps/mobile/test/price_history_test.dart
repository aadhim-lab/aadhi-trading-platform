// V3-04.02 touch charts on the phone, for the part the beta serves: an instrument's candles.
// V3-07.07: every figure shown is the text the server sent.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:aadhi_mobile/src/widgets/candle_chart.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

Map<String, dynamic> _candle(int minute, String open, String high, String low, String close) => {
  'start': DateTime.utc(2026, 12, 23, 9).add(Duration(minutes: minute)).toIso8601String(),
  'open': open,
  'high': high,
  'low': low,
  'close': close,
  'volume': '1200',
};

final _three = [
  _candle(0, '100.00', '104.00', '99.50', '103.00'),
  _candle(15, '103.00', '110.25', '102.00', '109.00'),
  _candle(30, '109.00', '109.50', '101.10', '102.40'),
];

void main() {
  Future<FakeServer> openInstrument(WidgetTester tester, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(400, 1600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.markets));
    await settle(tester);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    return t.server;
  }

  Finder figure(String label, String value) => find.text('$label $value', findRichText: true);

  Uri lastRead(FakeServer server) => server.calls('/v1/markets/candles').last.url;

  testWidgets('V3-04.02: the newest candle is read out, with the range shown, and marked simulated', (tester) async {
    final server = await openInstrument(tester, (server) => server.candles['15m'] = _three);
    expect(lastRead(server).queryParameters['instrument_id'], relianceId);
    expect(lastRead(server).queryParameters['interval'], '15m');
    expect(find.text('2026-12-23 09:30:00 UTC · down'), findsOneWidget);
    expect(figure(Strings.candleClose, '102.40'), findsOneWidget);
    expect(figure(Strings.lowestShown, '99.50'), findsOneWidget);
    expect(figure(Strings.highestShown, '110.25'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsWidgets);
  });

  testWidgets('V3-04.02: touching and dragging sideways reads other candles', (tester) async {
    await openInstrument(tester, (server) => server.candles['15m'] = _three);
    final chart = find.descendant(
      of: find.byType(CandleChart),
      matching: find.byWidgetPredicate((widget) => widget is GestureDetector),
    );
    final box = tester.getRect(chart);
    await tester.tapAt(box.centerLeft + const Offset(4, 0));
    await tester.pump();
    expect(find.text('2026-12-23 09:00:00 UTC · up'), findsOneWidget);
    expect(figure(Strings.candleHigh, '104.00'), findsOneWidget);
    await tester.dragFrom(box.centerLeft + const Offset(4, 0), Offset(box.width / 2, 0));
    await tester.pump();
    expect(find.text('2026-12-23 09:15:00 UTC · up'), findsOneWidget);
  });

  testWidgets('a screen reader can step through the candles', (tester) async {
    final semantics = tester.ensureSemantics();
    await openInstrument(tester, (server) => server.candles['15m'] = _three);
    final node = find.semantics.byLabel(Strings.priceHistoryOf('RELIANCE', 3));
    expect(node.evaluate().single.value, contains('Close 102.40, down'));
    tester.semantics.decrease(node);
    await tester.pump();
    expect(node.evaluate().single.value, contains('Close 109.00, up'));
    tester.semantics.increase(node);
    await tester.pump();
    expect(node.evaluate().single.value, contains('Close 102.40, down'));
    semantics.dispose();
  });

  testWidgets('V3-07.07: a figure is shown digit for digit, and direction is exact beyond ordinary numbers', (
    tester,
  ) async {
    await openInstrument(
      tester,
      (server) => server.candles['15m'] = [
        _candle(0, '9007199254740993.10', '9007199254740993.10', '9007199254740993.00', '9007199254740993.09'),
      ],
    );
    expect(figure(Strings.candleClose, '9007199254740993.09'), findsOneWidget);
    expect(find.text('2026-12-23 09:00:00 UTC · down'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('another candle length asks for that length and never keeps the old candles', (tester) async {
    final server = await openInstrument(tester, (server) => server.candles['15m'] = _three);
    await tester.tap(find.text('1 day'));
    await settle(tester);
    final asked = lastRead(server).queryParameters;
    expect(asked['interval'], '1d');
    expect(DateTime.parse(asked['to']!).difference(DateTime.parse(asked['from']!)), const Duration(days: 480));
    expect(find.byType(CandleChart), findsNothing);
    expect(find.text(Strings.noPriceHistory), findsOneWidget);
  });

  testWidgets('only the newest 120 candles are drawn', (tester) async {
    await openInstrument(
      tester,
      (server) => server.candles['15m'] = [
        _candle(0, '1', '999', '1', '1'),
        for (var i = 1; i <= 120; i++) _candle(i * 15, '100', '101', '99', '100'),
      ],
    );
    expect(tester.widget<CandleChart>(find.byType(CandleChart)).candles, hasLength(120));
    expect(figure(Strings.highestShown, '101'), findsOneWidget);
  });

  testWidgets('a minute later the candles are read again, and the candle being read stays', (tester) async {
    final server = await openInstrument(tester, (server) => server.candles['15m'] = _three);
    final before = server.calls('/v1/markets/candles').length;
    await tester.tapAt(tester.getRect(find.byType(CandleChart)).center);
    await tester.pump();
    server.candles['15m'] = [..._three.skip(1), _candle(45, '102.40', '105.00', '102.00', '104.80')];
    final reading = find.text('2026-12-23 09:15:00 UTC · up');
    expect(reading, findsOneWidget);
    await tester.pump(const Duration(minutes: 1));
    await settle(tester);
    expect(server.calls('/v1/markets/candles').length, before + 1);
    expect(reading, findsOneWidget);
  });

  testWidgets('a failed history does not hide the price', (tester) async {
    await openInstrument(tester, (server) => server.failing = {'/v1/markets/candles'});
    expect(find.text('2456.70 INR'), findsOneWidget);
    expect(find.byType(CandleChart), findsNothing);
    expect(find.text(Strings.noPriceHistory), findsNothing);
    expect(find.text(Strings.retry), findsOneWidget);
  });
}
