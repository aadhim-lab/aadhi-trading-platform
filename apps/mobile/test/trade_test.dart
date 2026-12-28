// V3-13.08 (order preview and submission), V3-13.09 (order lifecycle and cancel), V3-13.10
// (replace), client side. The order manager and risk service decide; these tests prove that
// the phone sends exactly what was reviewed, never sends an unanswered order as a new one,
// and hides nothing about what happened to it.
import 'dart:convert';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/orders/order_flow.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const place = 'Place simulated buy order';

void main() {
  final brand = loadBrand();

  Future<({FakeServer server, SessionController session, FakeDeviceAuth auth})> open(
    WidgetTester tester, {
    void Function(FakeServer)? arrange,
    List<String>? roles,
    bool appLock = false,
    DateTime Function()? clock,
  }) async {
    // Tall enough for a whole screen, so finding text needs no scrolling.
    tester.view.physicalSize = const Size(900, 4000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true, appLock: appLock, clock: clock);
    if (roles != null) {
      t.server.me['membership'] = {...t.server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    }
    arrange?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.trade);
    return (server: t.server, session: t.session, auth: t.auth);
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Finder button(String label) => find.ancestor(of: find.text(label), matching: find.bySubtype<ButtonStyleButton>());
  bool enabled(WidgetTester tester, String label) => tester.widget<ButtonStyleButton>(button(label)).onPressed != null;
  Finder field(String label) =>
      find.byWidgetPredicate((w) => w is TextField && (w.decoration?.labelText?.startsWith(label) ?? false));

  Future<void> enter(WidgetTester tester, {String quantity = '10', String limit = '2450.00'}) async {
    await tap(tester, button(Strings.newOrder));
    await tap(tester, find.text('RELIANCE'));
    await tester.enterText(field(Strings.quantityLabel), quantity);
    await tester.enterText(field(Strings.limitPrice), limit);
    await tester.pump();
  }

  Future<void> review(WidgetTester tester) async {
    await enter(tester);
    await tap(tester, button(Strings.reviewOrder));
  }

  List<Map<String, dynamic>> sent(FakeServer server) => [
    for (final r in server.calls('/v1/orders'))
      if (r.method == 'POST') jsonDecode(r.body) as Map<String, dynamic>,
  ];

  testWidgets('V3-14.05: the line about figures not for sharing is with the review, the orders and one order', (
    tester,
  ) async {
    const line = 'Contains figures derived from CoinDCX prices. Not for sharing.';
    final t = await open(
      tester,
      arrange: (s) {
        s.preview = {...previewJson(), 'sharing_notice': line};
        s.orders = [
          {...orderJson(), 'sharing_notice': line},
        ];
      },
    );
    expect(find.text(line), findsOneWidget);
    await tap(tester, find.byIcon(Icons.chevron_right).last);
    expect(find.text(line), findsOneWidget);
    await tester.binding.handlePopRoute();
    await settle(tester);
    await review(tester);
    expect(find.text(line), findsOneWidget);
    expect(sent(t.server), isEmpty);
  });

  testWidgets('V3-13.08: an order is reviewed with cost and risk check, then sent once, exactly as typed', (
    tester,
  ) async {
    final t = await open(tester);
    await enter(tester, quantity: '1,000', limit: '2450.05');
    await tap(tester, button(Strings.reviewOrder));
    expect(find.text('24500.00 INR'), findsOneWidget);
    expect(find.text('4.42 INR'), findsOneWidget); // the total, as the server stated it
    expect(find.text('12250.00 INR'), findsOneWidget); // the own money it ties up
    expect(find.text('67750.00 INR'), findsOneWidget); // and what stays free
    expect(find.text(Strings.ownMoneyNote('2')), findsOneWidget);
    expect(find.text(Strings.wouldBeAccepted), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsOneWidget);
    expect(sent(t.server), isEmpty); // nothing is sent by reviewing
    await tap(tester, button(place));
    final order = sent(t.server).single;
    expect(order, {
      ...order,
      'quantity': '1000',
      'limit_price': '2450.05',
      'stop_price': null,
      'side': 'BUY',
      'type': 'LIMIT',
      'time_in_force': 'DAY',
    });
    expect(jsonDecode(t.server.calls('/v1/orders/preview').single.body), order); // what was reviewed is what was sent
    expect(find.text(Strings.order), findsOneWidget);
    expect(find.text('Working'), findsOneWidget);
  });

  testWidgets('the review opens at its top, however far down the form was read', (tester) async {
    await open(tester);
    await enter(tester);
    tester.view.physicalSize = const Size(900, 900); // a phone's screen, so there is something to scroll
    await tester.pumpAndSettle();
    await tester.ensureVisible(button(Strings.reviewOrder));
    await tester.pumpAndSettle();
    ScrollPosition position() => Scrollable.of(tester.element(find.text(Strings.estimate))).position;
    await tap(tester, button(Strings.reviewOrder));
    expect(find.text(Strings.reviewTitle), findsOneWidget);
    expect(position().maxScrollExtent, greaterThan(0));
    expect(position().pixels, 0);
  });

  testWidgets('quantity and price must fit the lot and tick size before anything is sent', (tester) async {
    final t = await open(tester);
    await enter(tester, quantity: '1.5', limit: '2450.03');
    expect(find.text(Strings.multipleOf('1')), findsOneWidget);
    expect(find.text(Strings.multipleOf('0.05 INR')), findsOneWidget);
    expect(enabled(tester, Strings.reviewOrder), isFalse);
    await tester.enterText(field(Strings.quantityLabel), '-2');
    await tester.pump();
    expect(find.text(Strings.positiveNumber), findsOneWidget);
    expect(t.server.calls('/v1/orders/preview'), isEmpty);
  });

  test('typed numbers are compared exactly, however long', () {
    expect(TypedNumber.isMultipleOf('0.3', '0.1'), isTrue); // false with floating point
    expect(TypedNumber.isMultipleOf('9007199254740993.05', '0.05'), isTrue);
    expect(TypedNumber.isMultipleOf('9007199254740993.06', '0.05'), isFalse);
    for (final text in ['', '0', '0.00', '-1', '1e3', '.5', '1.', '01', 'abc']) {
      expect(TypedNumber.isPositive(text), isFalse, reason: text);
    }
  });

  test('money keeps every digit that means something', () {
    String shown(String amount) => Strings.money(api.Money(amount: amount, currency: 'INR'));
    expect(shown('100.050000'), '100.05 INR');
    expect(shown('100.000000'), '100.00 INR');
    expect(shown('100.053300'), '100.0533 INR');
    expect(shown('1000'), '1000 INR');
    expect(shown('0.10'), '0.10 INR');
  });

  testWidgets('an order risk would refuse cannot be placed, and the failed check is shown', (tester) async {
    final t = await open(
      tester,
      arrange: (s) => s.preview = previewJson(
        accepted: false,
        reasons: ['RISK_LIMIT'],
        failed: [
          {'check': 'max_order_notional', 'passed': false, 'limit': '20000', 'observed': '24500'},
        ],
      ),
    );
    await review(tester);
    expect(find.text(Strings.wouldBeRefused), findsOneWidget);
    expect(find.text(Strings.checkAgainstLimit('20000', '24500')), findsOneWidget);
    expect(find.text(place), findsNothing);
    t.server.preview = previewJson();
    await tap(tester, button(Strings.checkAgain));
    expect(find.text(place), findsOneWidget);
  });

  testWidgets('V3-02.04: an order in a contract shows the most it can lose before its margin', (tester) async {
    Map<String, dynamic> inr(String amount) => {'amount': amount, 'currency': 'INR'};
    final contract = {
      'largest_loss': inr('184252.50'),
      'margin': inr('22110.30'),
      'margin_in_total': inr('30110.30'),
      'free_cash': null,
      'basis': 'ASSUMED',
      'version': 'sim-margin@1',
      'simulated': true,
    };
    final t = await open(
      tester,
      arrange: (s) => s.preview = {
        ...previewJson(
          accepted: false,
          reasons: ['RISK_LIMIT'],
          failed: [
            {
              'check': 'margin_available',
              'passed': false,
              'limit': '20000',
              'observed': '22110.30 (ASSUMED, sim-margin@1)',
            },
          ],
        ),
        'contract': contract,
      },
    );
    await review(tester);
    expect(find.text('184252.50 INR'), findsOneWidget);
    expect(
      tester.getTopLeft(find.text(Strings.mostItCanLose)).dy,
      lessThan(tester.getTopLeft(find.text(Strings.orderValue)).dy),
    );
    expect(find.text('22110.30 INR'), findsOneWidget);
    expect(find.text('30110.30 INR'), findsOneWidget);
    expect(find.text(Strings.notKnown), findsOneWidget, reason: 'free cash that is not known is not shown as zero');
    expect(find.textContaining(Strings.marginAssumed), findsOneWidget);
    expect(find.text(Strings.ownMoneyTiedUp), findsNothing, reason: 'another rule, which would confuse here');
    expect(find.text(Strings.riskCheckHelp('margin_available')!), findsOneWidget);

    t.server.preview = previewJson();
    await tap(tester, button(Strings.checkAgain));
    expect(find.text(Strings.mostItCanLose), findsNothing);
    expect(find.text(Strings.ownMoneyTiedUp), findsOneWidget);
  });

  test('every check on contracts has a name and a way out in plain words', () {
    for (final check in [
      'contract_by_person',
      'contract_open',
      'contract_positions',
      'cover_kept',
      'margin_available',
      'margin_kept',
      'no_short_future',
      'option_sale_covered',
    ]) {
      expect(Strings.riskCheck(check), isNot(Strings.humanise(check)), reason: check);
      expect(Strings.riskCheckHelp(check), isNotNull, reason: check);
    }
  });

  testWidgets('a review older than 30 seconds must be checked again before the order can be placed', (tester) async {
    final t = await open(tester);
    await review(tester);
    await tester.pump(const Duration(seconds: 31));
    expect(find.text(Strings.estimateOld), findsOneWidget);
    expect(find.text(place), findsNothing);
    await tap(tester, button(Strings.checkAgain));
    expect(find.text(place), findsOneWidget);
    final looks = [for (final r in t.server.calls('/v1/orders/preview')) jsonDecode(r.body)['client_order_id']];
    expect(looks, hasLength(2));
    expect(looks.toSet(), hasLength(1)); // still the same order
  });

  testWidgets('a lost answer: the order is looked up, found, and never sent a second time', (tester) async {
    final t = await open(tester, arrange: (s) => s.loseAnswerOnce.add('/v1/orders'));
    await review(tester);
    await tap(tester, button(place));
    expect(find.text(Strings.orderNotConfirmed), findsOneWidget);
    expect(find.text(Strings.sendAgain), findsNothing); // not before looking
    await tap(tester, button(Strings.checkOrder));
    expect(find.text('Working'), findsOneWidget);
    expect(sent(t.server), hasLength(1));
    expect(t.server.orders, hasLength(1));
  });

  testWidgets('an order that never arrived is sent again under the same ID, only after looking', (tester) async {
    final t = await open(tester, arrange: (s) => s.dropOnce.add('POST /v1/orders'));
    await review(tester);
    await tap(tester, button(place));
    await tap(tester, button(Strings.checkOrder));
    expect(find.text(Strings.noRecord), findsOneWidget);
    await tap(tester, button(Strings.sendAgain));
    expect(find.text('Working'), findsOneWidget);
    expect({for (final o in sent(t.server)) o['client_order_id']}, hasLength(1));
    expect(t.server.orders, hasLength(1));
  });

  testWidgets('a failed look-up is not taken as "no record"', (tester) async {
    final t = await open(tester, arrange: (s) => s.loseAnswerOnce.add('/v1/orders'));
    await review(tester);
    await tap(tester, button(place));
    t.server.dropOnce.add('GET /v1/orders');
    await tap(tester, button(Strings.checkOrder));
    expect(find.text(Strings.noRecord), findsNothing);
    expect(find.text(Strings.sendAgain), findsNothing);
  });

  testWidgets('an unanswered order survives leaving the screen and the app lock, and blocks a new one', (tester) async {
    var now = DateTime(2026, 12, 23, 10);
    final t = await open(tester, appLock: true, clock: () => now, arrange: (s) => s.loseAnswerOnce.add('/v1/orders'));
    await review(tester);
    await tap(tester, button(place));
    await tester.pageBack();
    await settle(tester);
    expect(find.text(Strings.noAnswer), findsOneWidget);
    expect(find.text(Strings.newOrder), findsNothing);
    t.auth.ownerPresent = false;
    t.session.appLeftForeground();
    now = now.add(const Duration(minutes: 2));
    t.session.appReturnedToForeground();
    await settle(tester);
    expect(find.text(Strings.lockedTitle), findsOneWidget);
    t.auth.ownerPresent = true;
    await tester.runAsync(() => t.session.unlock('reason'));
    await settle(tester);
    await openSection(tester, Strings.trade);
    expect(find.text(Strings.noAnswer), findsOneWidget);
    await tap(tester, button(Strings.checkOrder));
    await tap(tester, button(Strings.checkOrder));
    expect(find.text('Working'), findsOneWidget);
    expect(t.server.orders, hasLength(1));
  });

  testWidgets('two orders with the same terms are two orders', (tester) async {
    final t = await open(tester);
    for (var i = 0; i < 2; i++) {
      await review(tester);
      await tap(tester, button(place));
      await tester.pageBack();
      await settle(tester);
    }
    expect({for (final o in sent(t.server)) o['client_order_id']}, hasLength(2));
  });

  testWidgets('an order risk refused is shown with its reason, and stays in the list', (tester) async {
    await open(tester, arrange: (s) => s.riskRefuses = true);
    await review(tester);
    await tap(tester, button(place));
    expect(find.text('Rejected by risk'), findsOneWidget);
    expect(find.text(Strings.reasonCodeText('RISK_LIMIT')), findsOneWidget);
    expect(find.text(Strings.cancelOrder), findsNothing);
    await tester.pageBack();
    await settle(tester);
    expect(find.text('Rejected by risk'), findsOneWidget);
  });

  testWidgets('V3-13.09: an open order is followed until it is filled, with its fills and charges', (tester) async {
    final t = await open(
      tester,
      arrange: (s) => s.orders = [orderJson(filled: '4', state: 'PARTIALLY_FILLED')],
    );
    await tap(tester, find.text('Buy 10 RELIANCE'));
    expect(find.text('Partly filled'), findsOneWidget);
    expect(find.text(Strings.fillAt('4', '2449.95 INR')), findsOneWidget);
    t.server.orders = [orderJson(filled: '10', state: 'FILLED')];
    await tester.pump(const Duration(seconds: 2));
    await settle(tester);
    expect(find.text('Filled'), findsWidgets);
    expect(find.text(Strings.cancelOrder), findsNothing);
    final reads = t.server.requests.length;
    await tester.pump(const Duration(seconds: 10));
    expect(t.server.requests, hasLength(reads)); // a finished order is not read again
  });

  testWidgets('V3-13.09: cancelling asks first, and says the order can still fill', (tester) async {
    final t = await open(tester, arrange: (s) => s.orders = [orderJson()]);
    await tap(tester, find.text('Buy 10 RELIANCE'));
    await tap(tester, button(Strings.cancelOrder));
    await tap(tester, button(Strings.keepOrder));
    expect(t.server.calls('/cancel'), isEmpty);
    await tap(tester, button(Strings.cancelOrder));
    await tap(tester, button(Strings.cancelThisOrder));
    expect(t.server.calls('/cancel'), hasLength(1));
    expect(find.text(Strings.orderCancelling), findsOneWidget);
    expect(find.text(Strings.cancelOrder), findsNothing);
  });

  testWidgets('an order the venue did not confirm says so', (tester) async {
    await open(tester, arrange: (s) => s.orders = [orderJson(state: 'UNKNOWN')]);
    await tap(tester, find.text('Buy 10 RELIANCE'));
    expect(find.text(Strings.orderUnknown), findsOneWidget);
    expect(find.text(Strings.changeOrder), findsNothing);
  });

  testWidgets('V3-13.10: a change sends only what differs and opens the order that replaced it', (tester) async {
    final t = await open(tester, arrange: (s) => s.orders = [orderJson()]);
    await tap(tester, find.text('Buy 10 RELIANCE'));
    await tap(tester, button(Strings.changeOrder));
    expect(enabled(tester, Strings.changeOrder), isFalse); // nothing differs yet
    await tester.enterText(field(Strings.limitPrice), '2455.00');
    await tester.pump();
    await tap(tester, button(Strings.changeOrder));
    final body = jsonDecode(t.server.calls('/replace').single.body) as Map<String, dynamic>;
    expect(body..removeWhere((_, v) => v == null), {'limit_price': '2455.00'});
    expect(find.text('2455.00 INR'), findsOneWidget);
    expect(find.text('Working'), findsOneWidget);
  });

  testWidgets('a change without an answer cannot be pressed again', (tester) async {
    final t = await open(
      tester,
      arrange: (s) => s
        ..orders = [orderJson()]
        ..loseAnswerOnce.add('replace'),
    );
    await tap(tester, find.text('Buy 10 RELIANCE'));
    await tap(tester, button(Strings.changeOrder));
    await tester.enterText(field(Strings.totalQuantity), '12');
    await tester.pump();
    await tap(tester, button(Strings.changeOrder));
    expect(find.text(Strings.changeNotConfirmed), findsOneWidget);
    expect(enabled(tester, Strings.changeOrder), isFalse);
    expect(t.server.calls('/replace'), hasLength(1));
  });

  testWidgets('when no order can be placed the section says why instead of offering one', (tester) async {
    final t = await open(tester, arrange: (s) => s.halts = [haltJson()]);
    expect(find.text(Strings.tradingStopped('Prices look wrong')), findsOneWidget);
    expect(find.text(Strings.newOrder), findsNothing);
    t.server
      ..halts = []
      ..riskPolicy = null;
    await openSection(tester, Strings.home);
    await openSection(tester, Strings.trade);
    expect(find.textContaining(Strings.noLimitsDetail), findsOneWidget);
    await tap(tester, button(Strings.openRisk));
    expect(find.widgetWithText(AppBar, Strings.risk), findsOneWidget);
  });

  testWidgets('a role that may only look is not offered orders, cancel or change', (tester) async {
    await open(tester, roles: ['ANALYST'], arrange: (s) => s.orders = [orderJson()]);
    expect(find.text(Strings.roleCannotTrade), findsOneWidget);
    expect(find.text(Strings.newOrder), findsNothing);
    await tap(tester, find.text('Buy 10 RELIANCE'));
    expect(find.text('Working'), findsOneWidget);
    expect(find.text(Strings.cancelOrder), findsNothing);
    expect(find.text(Strings.changeOrder), findsNothing);
  });

  testWidgets('only paper accounts can trade', (tester) async {
    await open(tester, arrange: (s) => s.accounts = [importedAccountJson()]);
    expect(find.text(Strings.noPaperAccount), findsOneWidget);
    expect(find.text(Strings.newOrder), findsNothing);
  });

  testWidgets('an instrument in Markets opens a ticket for it', (tester) async {
    await open(tester);
    await openSection(tester, Strings.markets);
    await tap(tester, find.text('RELIANCE').first);
    await tap(tester, button(Strings.trade));
    expect(find.text(Strings.newOrder), findsOneWidget);
    expect(find.text('RELIANCE · NSE'), findsOneWidget);
    expect(field(Strings.quantityLabel), findsOneWidget);
  });

  testWidgets('the portfolio is read again when it is opened, so fills show', (tester) async {
    final t = await open(tester);
    await openSection(tester, Strings.portfolio);
    final reads = t.server.calls('/portfolio').length;
    await openSection(tester, Strings.trade);
    await openSection(tester, Strings.portfolio);
    expect(t.server.calls('/portfolio').length, greaterThan(reads));
  });

  testWidgets('signing out with an order screen open leaves nothing behind', (tester) async {
    final t = await open(tester, arrange: (s) => s.loseAnswerOnce.add('/v1/orders'));
    await review(tester);
    await tap(tester, button(place));
    await tester.runAsync(t.session.signOut);
    await settle(tester);
    expect(find.text(Strings.orderNotConfirmed), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
