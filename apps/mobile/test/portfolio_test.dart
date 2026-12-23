// Rule 4: money is exact. Rule 7: simulated is labelled, and imported history is not
// passed off as simulated or as valued. V3-07.07: no fabricated figures.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();

  Future<FakeServer> openPortfolio(WidgetTester tester, void Function(FakeServer) arrange) async {
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.portfolio));
    await settle(tester);
    return t.server;
  }

  test('profit and loss always carry a sign and are never rounded', () {
    api.Money inr(String amount) => api.Money(amount: amount, currency: 'INR');
    expect(Strings.signedMoney(inr('567.00')), ('+567.00 INR', 1));
    expect(Strings.signedMoney(inr('-320.50')), ('\u2212320.50 INR', -1));
    expect(Strings.signedMoney(inr('0.00')), ('0.00 INR', 0));
    expect(Strings.signedMoney(inr('-0.000000000000000001')), ('\u22120.000000000000000001 INR', -1));
    expect(Strings.signedMoney(inr('9007199254740993.10')), ('+9007199254740993.10 INR', 1));
    expect(Strings.signedMoney(null), (Strings.noPrice, 0));
    expect(Strings.signedMoney(inr('1e5')).$1, Strings.noPrice);
  });

  testWidgets('a paper account shows the ledger\'s totals, signed, with the simulated badge', (tester) async {
    await openPortfolio(tester, (_) {});
    expect(find.text('100000.00 INR'), findsOneWidget);
    expect(find.text('+246.50 INR'), findsOneWidget);
    expect(find.text('\u2212320.50 INR'), findsOneWidget);
    expect(find.text('+567.00 INR'), findsNWidgets(2)); // the total and the one position
    expect(find.text('75432.10 INR'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsNWidgets(2));
    await tester.scrollUntilVisible(find.text('RELIANCE'), 200);
    expect(find.text('Qty 10 · Avg 2400.00 INR'), findsOneWidget);
    expect(find.text('24567.00 INR'), findsWidgets);
  });

  testWidgets('imported history without a price shows cost and realised profit only, never equity or a guess', (
    tester,
  ) async {
    await openPortfolio(tester, (server) {
      server.portfolio = importedPortfolioJson();
      server.positions = [positionJson(valued: false, simulated: false)];
    });
    expect(find.text(Strings.positionsCost), findsOneWidget);
    expect(find.text('24000.00 INR'), findsOneWidget);
    expect(find.text('+1500.00 INR'), findsOneWidget);
    expect(find.text(Strings.notTracked), findsOneWidget);
    expect(find.text(Strings.noMarketValue), findsOneWidget);
    expect(find.text('Positions value: ${Strings.noLicensedPrice}'), findsOneWidget);
    expect(find.textContaining('not checked with the broker'), findsOneWidget);

    // The ledger's unvalued placeholders must not reach the screen.
    expect(find.text(Strings.equity), findsNothing);
    expect(find.text(Strings.unrealisedPnl), findsNothing);
    expect(find.text(Strings.marketValue), findsNothing);
    expect(find.textContaining('999999.99'), findsNothing);
    expect(find.textContaining('888888.88'), findsNothing);
    // Imported history is real, not simulated: no badge on it.
    expect(find.byType(SimulatedBadge), findsNothing);

    await tester.scrollUntilVisible(find.text('RELIANCE'), 200);
    expect(find.text(Strings.noLicensedPrice), findsOneWidget);
  });

  testWidgets('an answer this build cannot read is reported as such; the screen does not crash', (tester) async {
    await openPortfolio(
      tester,
      (server) => server.portfolio = {...portfolioJson(), 'reconciliation_status': 'BRAND_NEW'},
    );
    expect(find.text('Something unexpected happened'), findsOneWidget);
    expect(find.textContaining('could not read'), findsOneWidget);
    expect(find.text(Strings.equity), findsNothing);
  });

  testWidgets('an account opened after sign-in: the token is renewed once and the portfolio then loads', (
    tester,
  ) async {
    final server = await openPortfolio(tester, (server) => server.tokensWithoutAccount.add('access-1'));
    expect(server.calls('/v1/auth/refresh'), hasLength(1));
    expect(find.text('100000.00 INR'), findsOneWidget);
  });
}
