// V3-13.11 (kill switch with a controlled resume), V3-13.07 (mandates), V3-13.12 (risk
// decisions), client side. The risk service decides; these tests prove that the phone sends
// exactly what was asked, never claims a stop it has no answer for, and hides nothing.
import 'dart:convert';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/risk/limit_fields.dart';
import 'package:aadhi_mobile/src/screens/emergency_stop.dart';
import 'package:aadhi_mobile/src/screens/risk_forms.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const practiceId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';

void main() {
  final brand = loadBrand();

  Future<FakeServer> open(WidgetTester tester, {void Function(FakeServer)? arrange, List<String>? roles}) async {
    // Tall enough for the whole Risk screen, so finding text needs no scrolling.
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    if (roles != null) {
      t.server.me['membership'] = {...t.server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    }
    arrange?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Future<void> openRisk(WidgetTester tester) => openSection(tester, Strings.risk);
  Future<void> openStop(WidgetTester tester) => tap(tester, find.byTooltip(Strings.emergencyStop));
  bool enabled(WidgetTester tester, String label) =>
      tester.widget<ButtonStyleButton>(find.widgetWithText(FilledButton, label)).onPressed != null;
  List<Map<String, dynamic>> sentStops(FakeServer server) => [
    for (final r in server.calls('/v1/risk/halts'))
      if (r.method == 'POST') jsonDecode(r.body) as Map<String, dynamic>,
  ];

  testWidgets('V3-11.07: the loss of the day stands next to its limit', (tester) async {
    await open(tester);
    await openRisk(tester);
    expect(find.text('Within the limits'), findsOneWidget);
    expect(find.text('\u22121200.00 INR'), findsOneWidget);
    expect(find.text('1200.00 INR of 15000.00 INR'), findsOneWidget);
    expect(find.text('0.24% of 10%'), findsOneWidget);
  });

  testWidgets('V3-11.07: a loss that is not known is never shown as none', (tester) async {
    await open(
      tester,
      arrange: (s) => s.riskStatus = riskStatusJson(state: 'UNKNOWN', unknown: 'ACCOUNT_VALUE_UNAVAILABLE'),
    );
    await openRisk(tester);
    expect(find.text('Orders that add risk are refused until the figures are known.'), findsOneWidget);
    expect(find.text('What the account is worth cannot be read now.'), findsOneWidget);
    expect(find.text('${Strings.notKnown} of 15000.00 INR'), findsOneWidget);
    expect(find.text('Within the limits'), findsNothing);
  });

  testWidgets('a reached limit says that orders which add risk are refused', (tester) async {
    await open(
      tester,
      arrange: (s) => s.riskStatus = riskStatusJson(state: 'REACHED', loss: '15000.00'),
    );
    await openRisk(tester);
    expect(find.text('Limit reached'), findsOneWidget);
    expect(find.text('Orders that add risk are refused.'), findsOneWidget);
  });

  testWidgets('V3-11.07: a pause after losing trades in a row says until when it lasts', (tester) async {
    await open(
      tester,
      arrange: (s) {
        s.riskStatus = riskStatusJson(state: 'REACHED');
        s.riskPauses = riskPausesJson(losses: 5, until: '2026-12-26T09:15:00Z');
      },
    );
    await openRisk(tester);
    expect(find.text(Strings.pausedAfterLosses(DateTime.utc(2026, 12, 26, 9, 15))), findsOneWidget);
    expect(find.text('5 of 5'), findsOneWidget);
  });

  testWidgets('V3-13.11: the emergency stop needs a reason, stops the workspace and says what is left open', (
    tester,
  ) async {
    final server = await open(tester);
    await openStop(tester);
    expect(enabled(tester, Strings.stopNow), isFalse);
    await tester.enterText(find.byType(TextField), '  Prices look wrong ');
    await tester.pump();
    await tap(tester, find.text(Strings.stopNow));
    expect(sentStops(server), [
      {'scope': 'TENANT', 'scope_id': null, 'reason': 'Prices look wrong', 'cancel_open_orders': true},
    ]);
    expect(find.text(Strings.stopped), findsOneWidget);
    await tap(tester, find.text(Strings.done));
    await openRisk(tester);
    expect(find.text('Whole workspace'), findsOneWidget);
    expect(find.text(Strings.statusStopped), findsOneWidget);
  });

  testWidgets('V3-13.11: a lost answer is never shown as stopped, and pressing again stops once', (tester) async {
    final server = await open(tester, arrange: (s) => s.loseAnswerOnce.add('/v1/risk/halts'));
    await openStop(tester);
    await tester.enterText(find.byType(TextField), 'Test');
    await tester.pump();
    await tap(tester, find.text(Strings.stopNow));
    expect(find.text(Strings.stopped), findsNothing);
    expect(find.text(Strings.stopNotConfirmed), findsOneWidget);
    await tap(tester, find.text(Strings.stopNow));
    expect(find.text(Strings.stopped), findsOneWidget);
    expect(server.halts, hasLength(1));
  });

  testWidgets('V3-13.11: a trader is offered only their own paper account, not the workspace', (tester) async {
    final server = await open(
      tester,
      roles: ['RETAIL_TRADER'],
      arrange: (s) => s.accounts = [importedAccountJson(), accountJson()],
    );
    await openStop(tester);
    expect(find.text(Strings.stopEverything), findsNothing);
    expect(find.text(Strings.onlyAccount('Practice account')), findsOneWidget);
    await tester.enterText(find.byType(TextField), 'Test');
    await tester.pump();
    await tap(tester, find.text(Strings.stopNow));
    expect(sentStops(server).single, containsPair('scope_id', practiceId));
    expect(sentStops(server).single, containsPair('scope', 'ACCOUNT'));
  });

  testWidgets('V3-13.11: a risk officer can stop the workspace even when the accounts cannot be read', (tester) async {
    final server = await open(tester);
    server.failing = {'/v1/accounts'};
    await openStop(tester);
    expect(find.text('The server had a problem'), findsOneWidget);
    await tester.enterText(find.byType(TextField), 'Test');
    await tester.pump();
    await tap(tester, find.text(Strings.stopNow));
    expect(find.text(Strings.stopped), findsOneWidget);
  });

  testWidgets('V3-13.11: resuming needs a note and the reconciliation check, and only then is sent', (tester) async {
    final server = await open(tester, arrange: (s) => s.halts = [haltJson(exposure: true)]);
    await openRisk(tester);
    expect(find.text(Strings.ordersStillOpen), findsOneWidget);
    await tap(tester, find.text(Strings.resume));
    expect(find.text(Strings.resumeExposure), findsOneWidget);
    expect(enabled(tester, Strings.resumeTrading), isFalse);
    await tester.enterText(find.byType(TextField), 'Prices checked');
    await tester.pump();
    expect(enabled(tester, Strings.resumeTrading), isFalse);
    await tap(tester, find.byType(CheckboxListTile));
    await tap(tester, find.widgetWithText(FilledButton, Strings.resumeTrading));
    expect(jsonDecode(server.calls('/resume').single.body), {
      'approval_note': 'Prices checked',
      'reconciliation_confirmed': true,
    });
    expect(find.byType(ResumeScreen), findsNothing);
    expect(find.text(Strings.statusResumed), findsOneWidget);
    expect(find.text(Strings.resume), findsNothing);
  });

  testWidgets('someone who may not resume is told who can', (tester) async {
    await open(tester, roles: ['RETAIL_TRADER'], arrange: (s) => s.halts = [haltJson()]);
    await openRisk(tester);
    expect(find.text(Strings.resume), findsNothing);
    expect(find.text(Strings.officerMustResume), findsOneWidget);
    expect(find.text(Strings.changeLimits), findsNothing);
  });

  testWidgets('a stop made elsewhere shows when the section is opened again', (tester) async {
    final server = await open(tester);
    await openRisk(tester);
    expect(find.text(Strings.neverStopped), findsOneWidget);
    server.halts = [haltJson()];
    await tester.pageBack();
    await settle(tester);
    await openRisk(tester);
    expect(find.text(Strings.neverStopped), findsNothing);
    expect(find.text('Whole workspace'), findsOneWidget);
  });

  testWidgets('one part failing does not hide the others, and is not shown as "never stopped"', (tester) async {
    final server = await open(tester);
    server.failing = {'/v1/risk/halts'};
    await openRisk(tester);
    expect(find.text('The server had a problem'), findsOneWidget);
    expect(find.text(Strings.neverStopped), findsNothing);
    expect(find.text('50000.00 INR'), findsOneWidget);
  });

  testWidgets('limits are shown exactly; an unset one says the platform default applies', (tester) async {
    await open(tester);
    await openRisk(tester);
    expect(find.text('50000.00 INR'), findsOneWidget);
    expect(find.text('12.5'), findsOneWidget);
    expect(find.text(Strings.platformDefault), findsNWidgets(5));
    expect(find.text(Strings.onlyTotalLimit), findsOneWidget);
  });

  testWidgets('no limits means every order is refused, and the screen says so', (tester) async {
    await open(tester, arrange: (s) => s.riskPolicy = null);
    await openRisk(tester);
    expect(find.textContaining(Strings.noLimitsDetail), findsOneWidget);
    expect(find.text(Strings.setLimits), findsOneWidget);
  });

  testWidgets('rule 4: changed limits are sent as the exact text typed, against the version shown', (tester) async {
    final server = await open(
      tester,
      arrange: (s) => s.riskPolicy = {
        ...riskPolicyJson(),
        'pauses': {'max_losing_streak': 3},
      },
    );
    await openRisk(tester);
    await tap(tester, find.text(Strings.changeLimits));
    final order = find.widgetWithText(TextField, '${LimitField.order.label} (INR)');
    await tester.enterText(order, '0');
    await tester.pump();
    expect(find.text(Strings.positiveNumber), findsOneWidget);
    expect(enabled(tester, Strings.saveLimits), isFalse);
    await tester.enterText(order, '9,007,199,254,740,993.10');
    await tester.pump();
    await tap(tester, find.text(Strings.saveLimits));
    final sent = server.requests.lastWhere((r) => r.method == 'PUT');
    expect(sent.headers['If-Match'], '"3"');
    final body = jsonDecode(sent.body) as Map<String, dynamic>;
    expect(body['max_order_notional'], {'amount': '9007199254740993.10', 'currency': 'INR'});
    expect(body['max_drawdown_pct'], '12.5');
    expect(body['price_collar_pct'], isNull);
    expect(body['max_losing_streak'], 3, reason: 'answered beside the other limits, and kept');
    expect(find.byType(LimitsScreen), findsNothing);
    expect(find.text('9007199254740993.10 INR'), findsOneWidget);
  });

  testWidgets('V3-11.04: shares of the total limit are shown, changed as typed, and a named one is kept', (
    tester,
  ) async {
    final server = await open(
      tester,
      arrange: (s) => s.riskPolicy = {
        ...riskPolicyJson(),
        'budgets': {
          'max_venue_exposure_pct': '60',
          'max_currency_exposure_pct': '75.5',
          'venue_budgets': [
            {'venue': 'SIM', 'max_exposure_pct': '40'},
          ],
        },
      },
    );
    await openRisk(tester);
    expect(find.text('75.5'), findsOneWidget);
    expect(find.text(Strings.shareForOnly('SIM')), findsOneWidget);
    expect(find.text(LimitField.strategyShare.label), findsNothing);
    await tap(tester, find.text(Strings.changeLimits));
    expect(find.text(Strings.namedSharesKept), findsOneWidget);
    await tester.enterText(find.widgetWithText(TextField, LimitField.venueShare.label), '');
    final together = find.widgetWithText(TextField, LimitField.togetherShare.label);
    await tester.enterText(together, '100.01');
    await tester.pump();
    expect(find.text(Strings.shareNumber), findsOneWidget);
    expect(enabled(tester, Strings.saveLimits), isFalse);
    await tester.enterText(together, '33.3333333333333333');
    await tester.pump();
    await tap(tester, find.text(Strings.saveLimits));
    final body = jsonDecode(server.requests.lastWhere((r) => r.method == 'PUT').body) as Map<String, dynamic>;
    final budgets = body['budgets'] as Map<String, dynamic>;
    expect(budgets['max_venue_exposure_pct'], isNull);
    expect(budgets['max_currency_exposure_pct'], '75.5');
    expect(budgets['max_correlated_exposure_pct'], '33.3333333333333333');
    expect(budgets['venue_budgets'], [
      {'venue': 'SIM', 'max_exposure_pct': '40'},
    ]);
  });

  test('V3-11.04: a share is above zero and at most 100; without one nothing about shares is sent', () {
    for (final bad in ['0', '0.0', '101', '100.5', '-1', '1e1', '.5']) {
      expect(LimitField.venueShare.problemWith(bad), Strings.shareNumber, reason: bad);
    }
    for (final good in ['100', '100.00', '0.5', '9', '99.99']) {
      expect(LimitField.venueShare.problemWith(good), isNull, reason: good);
    }
    expect(LimitField.toWire(const {}, 'INR').budgets, isNull);
    expect(LimitField.toWire(const {}, 'INR', budgets: api.RiskBudgets(maxVenueExposurePct: '5')).budgets, isNotNull);
    for (final check in ['venue', 'asset_class', 'currency', 'strategy', 'correlated']) {
      expect(Strings.riskCheck('${check}_budget'), startsWith('Share '));
    }
  });

  testWidgets('a refused limit names the field and what the server said about it', (tester) async {
    await open(
      tester,
      arrange: (s) =>
          s.refusedLimit = {'field': 'max_leverage', 'message': 'Above the platform limit.', 'code': 'risk_limit'},
    );
    await openRisk(tester);
    await tap(tester, find.text(Strings.changeLimits));
    await tap(tester, find.text(Strings.saveLimits));
    expect(find.byType(LimitsScreen), findsOneWidget);
    expect(find.text('Max leverage: Above the platform limit.'), findsOneWidget);
  });

  testWidgets('limits someone else changed meanwhile are not overwritten', (tester) async {
    final server = await open(tester);
    await openRisk(tester);
    await tap(tester, find.text(Strings.changeLimits));
    server.riskPolicy = {...riskPolicyJson(), 'version': 4};
    await tap(tester, find.text(Strings.saveLimits));
    expect(find.byType(LimitsScreen), findsOneWidget);
    expect(find.text('Changed since.'), findsOneWidget);
    expect(server.riskPolicy!['version'], 4);
  });

  testWidgets('V3-13.07: a mandate is approved only after its exact bounds are shown', (tester) async {
    final server = await open(tester, arrange: (s) => s.mandates = [mandateJson()]);
    await openRisk(tester);
    expect(find.text('Waiting for approval'), findsOneWidget);
    await tap(tester, find.text(Strings.review));
    expect(find.text('25000.00 INR'), findsOneWidget);
    expect(find.text('RELIANCE'), findsOneWidget);
    expect(server.calls('/approve'), isEmpty);
    await tap(tester, find.widgetWithText(FilledButton, Strings.approveMandate));
    expect(server.calls('/approve'), hasLength(1));
    expect(find.text(Strings.approved), findsOneWidget);
    await tap(tester, find.text(Strings.withdraw));
    await tap(tester, find.widgetWithText(FilledButton, Strings.withdrawMandate));
    expect(find.text('Withdrawn'), findsOneWidget);
  });

  testWidgets('V3-13.07: in an organisation the proposer cannot approve, but can always withdraw', (tester) async {
    await open(
      tester,
      roles: ['RISK_OFFICER'],
      arrange: (s) => s.mandates = [mandateJson(proposedBy: 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r')],
    );
    await openRisk(tester);
    expect(find.text(Strings.review), findsNothing);
    expect(find.text(Strings.withdraw), findsOneWidget);
  });

  testWidgets('V3-13.12: a rejected order shows its reason and the check that failed', (tester) async {
    await open(
      tester,
      arrange: (s) => s.decisions = [
        riskDecisionJson(),
        {
          ...riskDecisionJson(),
          'reason_codes': ['BRAND_NEW'],
        },
      ],
    );
    await openRisk(tester);
    expect(find.text(Strings.rejected), findsNWidgets(2));
    expect(find.text('Over a risk limit'), findsOneWidget);
    expect(find.text(Strings.reasonNotReadable), findsOneWidget);
    expect(find.text('${Strings.checksFailed}: Loss in one day'), findsNWidgets(2));
  });

  test('a count must be a whole number above zero; amounts take no exponent, sign or zero', () {
    for (final bad in ['0', '-1', '1e5', '1.', '.5', '01', '0.00', 'abc']) {
      expect(LimitField.order.problemWith(bad), Strings.positiveNumber, reason: bad);
    }
    expect(LimitField.order.problemWith('0.000000000000000001'), isNull);
    expect(LimitField.ordersPerMinute.problemWith('1.5'), Strings.wholeNumber);
    expect(LimitField.ordersPerMinute.problemWith('60'), isNull);
    expect(api.HaltScope.values.map(Strings.haltScope).toSet(), hasLength(api.HaltScope.values.length));
  });
}
