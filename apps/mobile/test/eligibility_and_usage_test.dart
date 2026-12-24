// V3-06.02 and V3-06.21, client side: what is permitted is shown with the reason, never as a
// statement about the law, and usage is shown as counts to those who may see it.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

Map<String, dynamic> ruleJson(
  String kind,
  String mode,
  String prices, {
  String? refused,
  String review = 'UNCONFIRMED',
}) => {
  'asset_class': kind,
  'mode': mode,
  'prices': prices,
  'allowed': refused == null,
  'reason_code': refused,
  'explanation': refused == null ? 'Simulated orders at generated prices.' : 'Refused because of $refused.',
  'legal_review': review,
  'needs': ['A lawyer has to confirm it.'],
};

void main() {
  Future<FakeServer> start(WidgetTester tester, List<String> roles, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    (t.server.me['membership'] as Map)['roles'] = roles;
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return t.server;
  }

  testWidgets('V3-06.02: what is permitted is never shown as legal advice', (tester) async {
    await start(
      tester,
      ['RETAIL_TRADER'],
      (s) => s.answers['/v1/eligibility'] = (_) => {
        'version': 1,
        'legal_review': 'UNCONFIRMED',
        'items': [
          ruleJson('EQUITY', 'PAPER', 'GENERATED'),
          ruleJson('EQUITY', 'AUTONOMOUS', 'REAL', refused: 'LIVE_TRADING_DISABLED'),
          ruleJson('OPTION', 'PAPER', 'GENERATED', refused: 'UNSUPPORTED_OPERATION'),
        ],
      },
    );
    await openSection(tester, Strings.eligibility);
    expect(find.text(Strings.notLegalAdvice), findsOneWidget);
    expect(find.text('Permitted here in 1 of 2 ways'), findsOneWidget);
    expect(find.text('Not permitted here'), findsOneWidget);
    await tester.tap(find.text('Share'));
    await tester.pumpAndSettle();
    expect(find.text('Paper · generated prices'), findsOneWidget);
    expect(find.text('Autonomous · real prices'), findsOneWidget);
    expect(find.text('Refused because of LIVE_TRADING_DISABLED.'), findsOneWidget);
    expect(find.text(Strings.legallyUnconfirmed), findsNWidgets(2));
    expect(find.text('• A lawyer has to confirm it.'), findsNWidgets(2));
  });

  testWidgets('V3-06.21: usage is shown per day, newest first, for the period chosen', (tester) async {
    final server = await start(
      tester,
      ['TENANT_ADMIN'],
      (s) => s.answers['/v1/usage'] = (_) => {
        'from': '2026-11-24',
        'to': '2026-12-23',
        'days': [
          {'day': '2026-12-20', 'meter': 'ORDER_CHECKS', 'quantity': 4},
          {'day': '2026-12-23', 'meter': 'ORDER_CHECKS', 'quantity': 3},
        ],
        'totals': [
          {'meter': 'ORDER_CHECKS', 'quantity': 7},
          {'meter': 'FILLS', 'quantity': 0},
        ],
      },
    );
    await openSection(tester, Strings.usage);
    expect(find.text('2026-11-24 to 2026-12-23, days in UTC'), findsOneWidget);
    expect(find.text('7'), findsOneWidget);
    expect(find.text('0'), findsOneWidget);
    expect(tester.getTopLeft(find.text('2026-12-23')).dy, lessThan(tester.getTopLeft(find.text('2026-12-20')).dy));
    await tester.tap(find.text(Strings.lastDays(7)));
    await settle(tester);
    final asked = server.calls('/v1/usage').last.url.queryParameters;
    final span = DateTime.parse(asked['to']!).difference(DateTime.parse(asked['from']!));
    expect(span, const Duration(days: 6));
  });

  testWidgets('a trader is not offered the usage of the workspace', (tester) async {
    await start(tester, ['TRADER_OPERATOR'], (_) {});
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.more));
    await settle(tester);
    expect(find.text(Strings.eligibility), findsOneWidget);
    expect(find.text(Strings.usage), findsNothing);
  });
}
