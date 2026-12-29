// V3-29.06, client side: the check-up of imported trades describes and does not advise (ADR 0084).
// What is not known is said to be not known, never shown as zero.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/brand/app_theme.dart';
import 'package:aadhi_mobile/src/screens/trade_checkup.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const path = '/v1/accounts/$importedAccountId/trade-checkup';
const minus = '\u2212';

Map<String, dynamic> resultsJson() => {
  'currency': 'INR',
  'basis': 'AFTER_CHARGES',
  'trades': 30,
  'gains': 18,
  'losses': 12,
  'result_before_charges': '1500.00',
  'charges': '620.40',
  'result': '879.60',
  'turned_by_charges': 3,
  'average_gain': '210.00',
  'average_loss': '-241.70',
  'largest_gain': '900.00',
  'largest_loss': '-1200.00',
  'median_seconds_held_gains': 5400,
  'median_seconds_held_losses': 950400,
  'holding': [
    {'group': 'SAME_DAY', 'trades': 20, 'gains': 14, 'result': '1400.00'},
    {'group': 'UP_TO_7_DAYS', 'trades': 0, 'gains': 0, 'result': '0.00'},
    {'group': 'UP_TO_30_DAYS', 'trades': 10, 'gains': 4, 'result': '-520.40'},
    {'group': 'OVER_30_DAYS', 'trades': 0, 'gains': 0, 'result': '0.00'},
  ],
  'opened_soon_after_loss': {'group': 'OPENED_SOON_AFTER_LOSS', 'trades': 7, 'gains': 2, 'result': '-640.00'},
  'instruments': [
    {'instrument_id': instrumentJson()['instrument_id'], 'trades': 30, 'gains': 18, 'result': '879.61'},
  ],
  'instruments_traded': 12,
  'comparisons': [
    {
      'habit': 'QUICK_REENTRY',
      'unit': 'SHARE',
      'after_loss': {'cases': 12, 'value': '0.5833'},
      'after_gain': {'cases': 18, 'value': '0.2222'},
    },
    {
      'habit': 'POSITION_SIZE',
      'unit': 'AMOUNT',
      'after_loss': {'cases': 12, 'value': '15000.00'},
      'after_gain': {'cases': 17, 'value': '9000.00'},
    },
    {
      'habit': 'ORDERS_NEXT_DAY',
      'unit': 'ORDERS',
      'after_loss': {'cases': 1, 'value': null},
      'after_gain': {'cases': 14, 'value': null},
    },
  ],
};

Map<String, dynamic> checkupJson({
  List<Map<String, dynamic>>? results,
  int orders = 64,
  Map<String, int> left = const {},
  String? sharing,
}) => {
  'account_id': importedAccountId,
  'first_trade_at': orders == 0 ? null : '2025-04-01T20:00:00Z',
  'last_trade_at': orders == 0 ? null : '2026-11-03T09:00:00Z',
  'orders': orders,
  'results': results ?? [resultsJson()],
  'left_out': {
    'sales_without_purchase': 0,
    'open_positions': 0,
    'ended_contracts': 0,
    'orders_without_time': 0,
    ...left,
  },
  'minimum_cases': 10,
  'fee_schedules': [
    {'version': 'zerodha-equity@2026-12-23', 'basis': 'SOURCED', 'description': 'Published rates'},
  ],
  'method': ['What was bought first is taken to be sold first.'],
  'notice': 'This describes your past trades. It is not advice.',
  'absences': <Object>[],
  'sharing_notice': sharing,
  'simulated': false,
};

void main() {
  Future<FakeServer> show(
    WidgetTester tester,
    Map<String, dynamic> Function(Map<String, String> query)? answer, {
    Size size = const Size(400, 3600),
    double text = 1,
  }) async {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    if (answer != null) t.server.answers[path] = answer;
    await tester.runAsync(t.session.restore);
    await tester.pumpWidget(
      BrandScope(
        brand: loadBrand(),
        child: MaterialApp(
          theme: buildTheme(loadBrand(), Brightness.light),
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(context).copyWith(textScaler: TextScaler.linear(text)),
            child: child!,
          ),
          home: TradeCheckupScreen(session: t.session, accountId: importedAccountId),
        ),
      ),
    );
    await settle(tester);
    return t.server;
  }

  Finder row(String label, String value) => find.ancestor(
    of: find.text(label),
    matching: find.ancestor(of: find.text(value), matching: find.byType(Row)),
  );

  testWidgets('shows the result after charges, what it was before them, and both sides', (tester) async {
    await show(tester, (_) => checkupJson());
    // The Indian day: 20:00 UTC on 1 April is already the 2nd there.
    expect(find.text('64 orders, 2025-04-02 to 2026-11-03'), findsOneWidget);
    expect(find.text(Strings.afterCharges), findsOneWidget);
    expect(row(Strings.result, '+879.60 INR'), findsOneWidget);
    expect(row(Strings.beforeCharges, '+1500.00 INR'), findsOneWidget);
    expect(row(Strings.charges, '620.40 INR'), findsOneWidget);
    expect(find.text('18 gained, 12 lost'), findsOneWidget);
    expect(find.text('3 trades gained before charges and did not after them.'), findsOneWidget);
    for (final figure in ['+210.00 INR', '${minus}241.70 INR', '+900.00 INR', '${minus}1200.00 INR']) {
      expect(find.text(figure), findsOneWidget);
    }
    expect(find.text('1 h 30 min'), findsOneWidget);
    expect(find.text('11 days'), findsOneWidget);
    expect(row('The same day', '+1400.00 INR'), findsOneWidget);
    expect(row('8 to 30 days', '${minus}520.40 INR'), findsOneWidget);
    expect(find.text('1 to 7 days'), findsNothing);
    expect(row('RELIANCE', '+879.61 INR'), findsOneWidget);
    expect(find.text(Strings.largestOf(1, 12)), findsOneWidget);
    expect(find.text('This describes your past trades. It is not advice.'), findsOneWidget);
    expect(find.text('\u2022'), findsNWidgets(2));
    expect(find.textContaining('zerodha-equity@2026-12-23'), findsOneWidget);
    // Own trades are real and not labelled as simulated; the banner of the app stays.
    expect(find.byType(SimulatedBadge), findsNothing);
    expect(find.byType(SimulatedBanner), findsOneWidget);
  });

  testWidgets('a comparison with too few cases says so with their number and has no figure', (tester) async {
    await show(tester, (_) => checkupJson());
    for (final text in ['58.33%', '22.22%', '15000.00 INR', '9000.00 INR', '17 cases', '1 case', '14 cases']) {
      expect(find.text(text), findsOneWidget);
    }
    expect(find.text(Strings.tooFew), findsNWidgets(2));
    expect(find.text(Strings.casesNeeded(10)), findsOneWidget);
    expect(find.text(Strings.openedSoonAfterLoss(7, 2, '${minus}640.00 INR')), findsOneWidget);
  });

  testWidgets('unknown charges are not known and never zero', (tester) async {
    await show(
      tester,
      (_) => checkupJson(
        results: [
          {
            ...resultsJson(),
            'basis': 'BEFORE_CHARGES',
            'charges': null,
            'turned_by_charges': null,
            'result': '1500.00',
            'average_loss': null,
          },
        ],
      ),
    );
    expect(find.text(Strings.beforeCharges), findsNWidgets(2));
    expect(find.text(Strings.afterCharges), findsNothing);
    expect(row(Strings.charges, Strings.chargesNotKnown), findsOneWidget);
    expect(find.text(Strings.chargesNotTakenOff), findsOneWidget);
    expect(find.text(Strings.chargesEstimate), findsNothing);
    expect(find.text(Strings.checkupNone), findsOneWidget);
  });

  testWidgets('says what is not counted and who may not see the figures', (tester) async {
    await show(
      tester,
      (_) => checkupJson(
        left: {'sales_without_purchase': 2, 'open_positions': 1, 'ended_contracts': 1},
        sharing: 'Not for sharing.',
      ),
    );
    expect(find.text(Strings.salesWithoutPurchase(2)), findsOneWidget);
    expect(find.text(Strings.endedContracts(1)), findsOneWidget);
    expect(find.text('1 position is still held and not counted.'), findsOneWidget);
    expect(find.textContaining('a date but no time'), findsNothing);
    expect(find.text('Not for sharing.'), findsOneWidget);
  });

  testWidgets('another period is asked for, and its figures replace the others', (tester) async {
    final server = await show(tester, (query) => query.isEmpty ? checkupJson() : checkupJson(orders: 0, results: []));
    await tester.tap(find.text('Everything you imported'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('The last 90 days').last);
    await tester.pumpAndSettle();
    await settle(tester);
    expect(find.text(Strings.checkupNothingInPeriod), findsOneWidget);
    expect(find.text(Strings.afterCharges), findsNothing);
    final asked = server.calls(path);
    expect(asked, hasLength(2));
    expect(asked.first.url.queryParameters, isEmpty);
    final from = DateTime.parse(asked.last.url.queryParameters['from']!);
    expect(from.isUtc, isTrue);
    expect(DateTime.now().difference(from).inDays, 90);
  });

  testWidgets('says so when there is nothing yet, and when the server is from before this', (tester) async {
    await show(tester, (_) => checkupJson(orders: 0, results: []));
    expect(find.text(Strings.checkupNoTrades), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
    await show(tester, null);
    expect(find.text(Strings.checkupUnavailable), findsOneWidget);
  });

  testWidgets('fits a small phone with text at double size', (tester) async {
    await show(tester, (_) => checkupJson(), size: const Size(320, 9000), text: 2);
    expect(tester.takeException(), isNull);
    expect(find.text(Strings.howWorkedOut), findsOneWidget);
  });

  testWidgets('opens from the portfolio of an imported account, and not from a paper one', (tester) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server
      ..portfolio = {...importedPortfolioJson(), 'account_id': importedAccountId}
      ..accounts = [importedAccountJson()]
      ..answers[path] = (_) => checkupJson();
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.portfolio));
    await settle(tester);
    await tester.tap(find.text(Strings.checkup));
    await settle(tester);
    await tester.pumpAndSettle();
    expect(find.byType(TradeCheckupScreen), findsOneWidget);
    expect(t.server.calls(path), hasLength(1));

    await tester.pageBack();
    await tester.pumpAndSettle();
    t.server
      ..accounts = [accountJson()]
      ..portfolio = portfolioJson();
    await tester.drag(find.byType(ListView).last, const Offset(0, 1500));
    await tester.pump(const Duration(seconds: 1));
    await settle(tester);
    expect(find.text(Strings.checkup, skipOffstage: false), findsNothing);
  });

  test('names a time held in words', () {
    expect([null, 20, 2700, 7200, 11100, 86400, 1036800].map(Strings.held), [
      'Not known',
      'under 1 min',
      '45 min',
      '2 h',
      '3 h 5 min',
      '1 day',
      '12 days',
    ]);
  });
}
