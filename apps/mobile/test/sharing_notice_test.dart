// V3-14.05, client side: the line that must stay with figures from a restricted provider is
// shown wherever the app shows those figures, in the server's own words.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'reports_test.dart' show reportJson;
import 'research_and_costs_test.dart' as costs;
import 'support/fakes.dart';
import 'watchlists_test.dart' show listJson, priceAlertJson;

const line = 'Contains figures derived from CoinDCX prices. Not for sharing.';

void main() {
  Future<void> open(WidgetTester tester, String section, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(500, 3000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, section);
  }

  testWidgets('with the portfolio and its positions', (tester) async {
    await open(tester, Strings.portfolio, (s) {
      s.portfolio = {...s.portfolio, 'sharing_notice': line};
      s.positions = [
        for (final p in s.positions) {...p, 'sharing_notice': line},
      ];
    });
    expect(find.text(line), findsNWidgets(2));
  });

  testWidgets('not where the server sends none', (tester) async {
    await open(tester, Strings.portfolio, (_) {});
    expect(find.byIcon(Icons.lock_outline), findsNothing);
  });

  testWidgets('with a report', (tester) async {
    await open(tester, Strings.reports, (s) {
      s.answers['/v1/reports'] = (_) => {
        'items': [
          {...reportJson(), 'sharing_notice': line},
        ],
        'next_cursor': null,
      };
    });
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('with the cost totals, the list of orders and one order', (tester) async {
    await open(tester, Strings.costs, (s) {
      s.answers['/v1/tca/summary'] = (_) => {...costs.summary(), 'sharing_notice': line};
      s.answers['/v1/tca/orders'] = (_) => {
        'items': [
          {...costs.report(), 'sharing_notice': line},
        ],
        'next_cursor': null,
      };
    });
    expect(find.text(line), findsNWidgets(2));
    await tester.tap(find.byIcon(Icons.chevron_right).last);
    await settle(tester);
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('with the list of opportunities and one of them', (tester) async {
    final idea = {...costs.candidate(), 'sharing_notice': line};
    await open(tester, Strings.opportunities, (s) {
      s.answers['/v1/opportunities'] = (_) => {
        'items': [idea],
        'next_cursor': null,
      };
      s.answers['/v1/opportunities/${costs.candidateId}/evidence'] = (_) => {
        'candidate': idea,
        'attestation': null,
        'plain_reason': 'Proposed to risk.',
        'simulated': true,
        'sharing_notice': line,
      };
    });
    expect(find.text(line), findsOneWidget);
    await tester.tap(find.byIcon(Icons.chevron_right).last);
    await settle(tester);
    expect(find.text(line), findsOneWidget);
  });

  void restrictedPrices(FakeServer s) {
    s.instruments = [
      {...instrumentJson(), 'data_source': 'EXCHANGE_PUBLIC_INTERNAL', 'sharing_notice': line},
    ];
    s.quotes = [
      {...quoteJson(), 'data_source': 'EXCHANGE_PUBLIC_INTERNAL', 'sharing_notice': line},
    ];
    s.candlesSharingNotice = line;
    s.candles['15m'] = [
      {
        'start': '2026-12-23T10:00:00Z',
        'open': '100.00',
        'high': '104.00',
        'low': '99.50',
        'close': '103.00',
        'volume': '1200',
      },
    ];
  }

  testWidgets('with the market list, an instrument and its chart', (tester) async {
    await open(tester, Strings.markets, restrictedPrices);
    expect(find.text(line), findsOneWidget);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    expect(find.text(line), findsNWidgets(2));
  });

  testWidgets('with a list of one\'s own', (tester) async {
    await open(tester, Strings.markets, (s) {
      restrictedPrices(s);
      final list = listJson([relianceId]);
      s.answers['/v1/markets/watchlists'] = (_) => {
        'items': [list],
        'next_cursor': null,
      };
      s.answers['/v1/markets/watchlists/${list['watchlist_id']}'] = (_) => list;
    });
    await tester.tap(find.text(Strings.myLists));
    await settle(tester);
    await tester.tap(find.text('Morning'));
    await settle(tester);
    expect(find.text('RELIANCE'), findsOneWidget);
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('once with several price alerts', (tester) async {
    await open(tester, Strings.markets, (s) {
      s.answers['GET /v1/markets/price-alerts'] = (_) => {
        'items': [
          for (final status in ['ACTIVE', 'TRIGGERED']) {...priceAlertJson(status: status), 'sharing_notice': line},
        ],
        'next_cursor': null,
      };
    });
    await tester.tap(find.text(Strings.priceAlerts));
    await settle(tester);
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('with the price beside a new order', (tester) async {
    await open(tester, Strings.markets, restrictedPrices);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    await tester.tap(find.text(Strings.trade).first);
    await settle(tester);
    expect(find.text(Strings.dataSource(api.DataSource.EXCHANGE_PUBLIC_INTERNAL)), findsOneWidget);
    expect(find.text(line), findsOneWidget);
  });
}
