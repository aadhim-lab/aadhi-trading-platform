// V3-09.07 and V3-09.19, client side: a proposal is asked for inside an approved permission,
// shows what risk would refuse, places nothing, and each order still goes through the ticket.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'strategies_test.dart' show strategyJson, versionId;
import 'support/fakes.dart';

const accountId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
const url = '/v1/rebalances/proposal';

Map<String, dynamic> _money(String amount) => {'amount': amount, 'currency': 'INR'};

/// As the order manager's own tests describe its answers.
Map<String, dynamic> proposalJson({bool refused = false}) => {
  'account_id': accountId,
  'mandate_id': 'mnd_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'capital': _money('20000'),
  'unallocated_pct': '60',
  'lines': [
    {
      'instrument_id': relianceId,
      'target_weight_pct': '40',
      'target_value': _money('8000'),
      'current_quantity': '1',
      'current_value': _money('2450.00'),
      'action': refused ? 'BLOCKED' : 'BUY',
      'quantity': refused ? '0' : '2',
      'estimated_notional': refused ? null : _money('4900.00'),
      'reason_codes': refused ? ['RISK_LIMIT'] : <String>[],
      'note': refused ? 'The risk service would refuse this order (max_order_notional).' : null,
      'order': refused
          ? null
          : {
              'account_id': accountId,
              'instrument_id': relianceId,
              'side': 'BUY',
              'type': 'MARKET',
              'quantity': '2',
              'time_in_force': 'DAY',
              'client_order_id': 'rebalance-1',
            },
    },
  ],
  'as_of': '2026-12-23T10:15:00Z',
  'sharing_notice': 'Contains figures derived from CoinDCX prices. Not for sharing.',
  'mode': 'PAPER',
  'simulated': true,
};

void main() {
  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Finder field(String label) =>
      find.byWidgetPredicate((w) => w is TextField && (w.decoration?.labelText?.startsWith(label) ?? false));
  Finder button(String label) => find.ancestor(of: find.text(label), matching: find.bySubtype<ButtonStyleButton>());
  bool enabled(WidgetTester tester, String label) => tester.widget<ButtonStyleButton>(button(label)).onPressed != null;

  Future<FakeServer> open(WidgetTester tester, {bool approved = true, bool refused = false}) async {
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.mandates = [
      {...mandateJson(), 'status': approved ? 'APPROVED' : 'PROPOSED'},
    ];
    (t.server.mandates.single['terms'] as Map)['strategy_version_ids'] = [versionId];
    (t.server.mandates.single['terms'] as Map)['expires_at'] = '2099-01-01T00:00:00Z';
    t.server.answers['GET /v1/strategy-versions/$versionId'] = (_) => {
      ...strategyJson(status: 'PAPER'),
      'version': (strategyJson()['versions'] as List).single,
    };
    t.server.answers['POST $url'] = (_) => proposalJson(refused: refused);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.trade);
    await tap(tester, find.text(Strings.rebalance));
    return t.server;
  }

  Future<void> ask(WidgetTester tester) async {
    await tap(tester, find.text(Strings.botPermission));
    await tap(tester, find.text('Slow trend · Version 2').last);
    await tester.enterText(field(Strings.toSpread), '20,000');
    await tester.enterText(field(Strings.shareOf('RELIANCE')), '40');
    await tester.pump();
    await tap(tester, button(Strings.seeProposal));
  }

  List<Map<String, dynamic>> orders(FakeServer server) => [
    for (final r in server.calls('/v1/orders'))
      if (r.method == 'POST') jsonDecode(r.body) as Map<String, dynamic>,
  ];

  testWidgets('V3-09.07: a proposal places nothing; its order is reviewed and placed in the ticket', (tester) async {
    final server = await open(tester);
    await ask(tester);
    final sent = jsonDecode(server.calls(url).single.body) as Map<String, dynamic>;
    expect(sent['mandate_id'], 'mnd_01jg2m4t6y8a0c2e4g6j8m0p2r');
    expect(sent['strategy_version_id'], versionId);
    expect(sent['capital'], _money('20000'));
    expect(sent['targets'], [
      {'instrument_id': relianceId, 'weight_pct': '40'},
    ]);
    expect(find.text('Buy 2 RELIANCE'), findsOneWidget);
    expect(find.text('60%'), findsOneWidget);
    expect(orders(server), isEmpty);

    await tap(tester, button(Strings.openInTicket));
    expect(orders(server), isEmpty);
    await tap(tester, button(Strings.reviewOrder));
    await tap(tester, button('Place simulated buy order'));
    final order = orders(server).single;
    expect((order['side'], order['type'], order['quantity']), ('BUY', 'MARKET', '2'));
    await tap(tester, find.byType(BackButton));
    // The line cannot be placed a second time.
    expect(find.text(Strings.orderWasPlaced), findsOneWidget);
    expect(find.text(Strings.openInTicket), findsNothing);
  });

  testWidgets('V3-09.07: leaving the ticket without an order leaves the line open', (tester) async {
    await open(tester);
    await ask(tester);
    await tap(tester, button(Strings.openInTicket));
    await tap(tester, find.byType(BackButton));
    expect(find.text(Strings.orderWasPlaced), findsNothing);
    expect(enabled(tester, Strings.openInTicket), isTrue);
    // Another share is another question: the old answer goes.
    await tester.enterText(field(Strings.shareOf('RELIANCE')), '50');
    await tester.pump();
    expect(find.text(Strings.openInTicket), findsNothing);
  });

  testWidgets('V3-14.05: the line about figures not for sharing is with the proposal', (tester) async {
    await open(tester);
    await ask(tester);
    expect(find.text('Contains figures derived from CoinDCX prices. Not for sharing.'), findsOneWidget);
  });

  testWidgets('V3-09.19: what risk would refuse is shown with its reason and offers no order', (tester) async {
    await open(tester, refused: true);
    await ask(tester);
    expect(find.text('RELIANCE: ${Strings.notProposed}'), findsOneWidget);
    expect(find.textContaining('max_order_notional'), findsOneWidget);
    expect(find.text(Strings.openInTicket), findsNothing);
  });

  testWidgets('V3-09.19: shares and capital outside the permission are not sent', (tester) async {
    final server = await open(tester);
    await tap(tester, find.text(Strings.botPermission));
    await tap(tester, find.text('Slow trend · Version 2').last);
    expect(enabled(tester, Strings.seeProposal), isFalse); // no share given
    final share = field(Strings.shareOf('RELIANCE'));
    for (final (typed, good) in [('101', false), ('-1', false), ('1e1', false), ('0', true), ('12.5', true)]) {
      await tester.enterText(share, typed);
      await tester.pump();
      expect(enabled(tester, Strings.seeProposal), good, reason: typed);
    }
    await tester.enterText(field(Strings.toSpread), '25000.01');
    await tester.pump();
    expect(enabled(tester, Strings.seeProposal), isFalse);
    expect(server.calls(url), isEmpty);
  });

  testWidgets('V3-09.19: without an approved permission there is nothing to ask', (tester) async {
    await open(tester, approved: false);
    expect(find.text(Strings.rebalanceNeedsPermission), findsOneWidget);
    expect(find.text(Strings.seeProposal), findsNothing);
  });
}
