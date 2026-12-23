// V3-13.02 market data on the phone. V3-07.04: a stale price is marked, never hidden.
// V3-07.07: no fabricated quotes; a price is shown exactly as the server sent it.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();

  Future<void> settle(WidgetTester tester) async {
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await tester.pumpAndSettle();
  }

  Future<FakeServer> openMarkets(WidgetTester tester, void Function(FakeServer) arrange) async {
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.markets));
    await settle(tester);
    return t.server;
  }

  testWidgets('V3-13.02: instruments are listed with their latest price and where it came from', (tester) async {
    await openMarkets(tester, (_) {});
    expect(find.text('RELIANCE'), findsOneWidget);
    expect(find.text('Reliance Industries · NSE · Equity'), findsOneWidget);
    expect(find.text('2456.70 INR'), findsOneWidget);
    expect(find.text('Synthetic data'), findsOneWidget);
    expect(find.text(Strings.stale), findsNothing);
  });

  testWidgets('V3-07.07: a price is shown digit for digit, never rounded through a floating-point number', (
    tester,
  ) async {
    await openMarkets(tester, (server) {
      server.instruments = [
        instrumentJson(
          id: bitcoinId,
          symbol: 'SHIB/INR',
          name: 'Shiba Inu',
          venue: 'COINDCX',
          assetClass: 'CRYPTO_SPOT',
        ),
        instrumentJson(),
      ];
      server.quotes = [quoteJson(id: bitcoinId, last: '0.000012345678901234'), quoteJson(last: '9007199254740993.10')];
    });
    expect(find.text('0.000012345678901234 INR'), findsOneWidget);
    expect(find.text('9007199254740993.10 INR'), findsOneWidget);
    expect(find.text('Shiba Inu · COINDCX · Crypto spot'), findsOneWidget);
  });

  testWidgets('V3-07.04: a stale price is still shown and is marked stale in words', (tester) async {
    await openMarkets(tester, (server) => server.quotes = [quoteJson(stale: true)]);
    expect(find.text('2456.70 INR'), findsOneWidget);
    expect(find.text(Strings.stale), findsOneWidget);
  });

  testWidgets('an instrument without a quote says so instead of showing a number', (tester) async {
    await openMarkets(tester, (server) => server.quotes = [quoteJson(last: null)]);
    expect(find.text(Strings.noPrice), findsOneWidget);
    expect(find.textContaining('null'), findsNothing);
    expect(find.textContaining('0.00'), findsNothing);
  });

  testWidgets('search asks the server; the phone does not filter a partial list itself', (tester) async {
    final server = await openMarkets(tester, (server) {
      server.instruments = [instrumentJson(), instrumentJson(id: bitcoinId, symbol: 'TCS', name: 'Tata Consultancy')];
      server.quotes = [];
    });
    expect(find.text('RELIANCE'), findsOneWidget);
    await tester.enterText(find.byType(TextField), 'tcs');
    await tester.pump(const Duration(milliseconds: 400));
    await settle(tester);
    expect(server.calls('/v1/markets/instruments').last.url.queryParameters['q'], 'tcs');
    expect(find.text('TCS'), findsOneWidget);
    expect(find.text('RELIANCE'), findsNothing);
  });

  testWidgets('the instrument screen shows the quote, its time and source, the trading rules and the simulated strip', (
    tester,
  ) async {
    await openMarkets(tester, (server) => server.quotes = [quoteJson(stale: true)]);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    expect(find.text('${brand.simulatedLabel} · ${Strings.paperOnly}'), findsOneWidget);
    expect(find.text('2456.70 INR'), findsOneWidget);
    expect(find.text('2456.65 INR'), findsOneWidget);
    expect(find.text('2026-12-23 10:15:00 UTC'), findsOneWidget);
    expect(find.text(Strings.staleDetail), findsOneWidget);
    expect(find.text('Synthetic data'), findsNWidgets(2));
    await tester.scrollUntilVisible(find.text(Strings.status), 200);
    expect(find.text('0.05 INR'), findsOneWidget);
    expect(find.text('XNSE'), findsOneWidget);
  });
}
