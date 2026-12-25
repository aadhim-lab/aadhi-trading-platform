// V3-17.08, client side: how old a real price was when it stood on the screen.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/api/screen_lag.dart';
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

/// Shows the time that the test gives it.
class _Watch implements Stopwatch {
  Duration shown = Duration.zero;

  @override
  Duration get elapsed => shown;
  @override
  void start() {}
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

final _served = DateTime.utc(2026, 12, 25, 5);

api.QuoteList _answer(List<(int, String, bool)> prices, {bool dated = true}) => api.QuoteList.fromJson({
  'items': [
    for (final (age, source, stale) in prices)
      {
        ...quoteJson(stale: stale),
        'data_source': source,
        'as_of': _served.subtract(Duration(milliseconds: age)).toIso8601String(),
      },
  ],
  if (dated) 'served_at': _served.toIso8601String(),
})!;

void main() {
  late _Watch watch;
  late ScreenLag lag;
  late List<int?> sent;

  Future<void> ask(api.QuoteList answer, [api.QuoteList? more]) => lag.around([
    for (final part in [answer, ?more])
      (ms) async {
        sent.add(ms);
        return part;
      },
  ]);

  void prepare() {
    watch = _Watch();
    sent = [];
    lag = ScreenLag(stopwatch: () => watch);
    addTearDown(lag.dispose);
  }

  final real = _answer([(300, 'EXCHANGE_PUBLIC_INTERNAL', false)]);

  testWidgets('V3-17.08: the age at the server and the time until it is drawn go out once', (tester) async {
    prepare();
    await ask(real);
    watch.shown = const Duration(microseconds: 450100);
    await tester.pump();
    await ask(_answer([]));
    await tester.pump();
    await ask(_answer([]));
    expect(sent, [null, 751, null]);
  });

  testWidgets('V3-17.08: the oldest real price counts; generated and stale prices do not', (tester) async {
    prepare();
    await ask(
      _answer([
        (200, 'EXCHANGE_PUBLIC_INTERNAL', false),
        (700, 'LICENSED', false),
        (5000, 'SYNTHETIC', false),
        (9000, 'LICENSED', true),
      ]),
    );
    await tester.pump();
    await ask(_answer([(50, 'SYNTHETIC', false)]));
    await tester.pump();
    await ask(_answer([(50, 'LICENSED', false)], dated: false));
    await tester.pump();
    await ask(real);
    expect(sent, [null, 700, null, null]);
  });

  testWidgets('V3-17.08: nothing is sent for an answer that was never drawn or while the app was away', (tester) async {
    prepare();
    await ask(real);
    await ask(real); // the first was replaced before it was drawn
    await tester.pump();
    for (final state in [AppLifecycleState.inactive, AppLifecycleState.hidden]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    for (final state in [AppLifecycleState.inactive, AppLifecycleState.resumed]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await ask(real);
    expect(sent, [null, null, null]);
  });

  testWidgets('V3-17.08: prices that one screen reads in parts count together', (tester) async {
    prepare();
    await ask(_answer([(900, 'LICENSED', false)]), real);
    await tester.pump();
    await ask(real, real);
    expect(sent, [null, null, 900, null]);
  });

  testWidgets('V3-17.08: a number that did not reach the server goes with the next request', (tester) async {
    prepare();
    await ask(real);
    await tester.pump();
    await expectLater(lag.around([(ms) => throw const ApiFailure(kind: ApiFailureKind.offline)]), throwsA(anything));
    await ask(real);
    expect(sent, [null, 300]);
  });

  testWidgets('V3-17.08: a very long wait is sent as the longest the contract takes', (tester) async {
    prepare();
    await ask(real);
    watch.shown = const Duration(hours: 1);
    await tester.pump();
    await ask(real);
    expect(sent.last, ScreenLag.longest);
  });

  testWidgets('V3-17.08: the app sends it with its next request for prices', (tester) async {
    final t = buildSession(signedIn: true);
    t.server.quotes = [
      {...quoteJson(), 'data_source': 'EXCHANGE_PUBLIC_INTERNAL'},
    ];
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.markets);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    final asked = [for (final call in t.server.calls('/v1/markets/quotes')) call.url.queryParameters['screen_lag_ms']];
    expect(asked.first, isNull);
    expect(int.parse(asked[1]!), inInclusiveRange(1500, ScreenLag.longest));
  });
}
