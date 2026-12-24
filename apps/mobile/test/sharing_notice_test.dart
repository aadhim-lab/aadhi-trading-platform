// V3-14.05, client side: the line that must stay with figures from a restricted provider is
// shown wherever the app shows those figures, in the server's own words.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'reports_test.dart' show reportJson;
import 'research_and_costs_test.dart' as costs;
import 'support/fakes.dart';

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
}
