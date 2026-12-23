// V3-13.07, client side: a bot's permission is proposed with exact bounds, allows nothing by
// itself, and is approved in a separate step by someone who may.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'strategies_test.dart' show strategyJson, versionId;
import 'support/fakes.dart';

void main() {
  Future<FakeServer> open(
    WidgetTester tester, {
    List<String> roles = const ['RETAIL_TRADER'],
    List<Map<String, dynamic>>? strategies,
  }) async {
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.me['membership'] = {...t.server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    t.server.answers['/v1/strategies'] = (_) => {
      'items': strategies ?? [strategyJson()],
      'next_cursor': null,
    };
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.risk);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  List<Map<String, dynamic>> proposals(FakeServer server) => [
    for (final r in server.calls('/v1/mandates'))
      if (r.method == 'POST') jsonDecode(r.body) as Map<String, dynamic>,
  ];

  VoidCallback? propose(WidgetTester tester) =>
      tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.proposePermission)).onPressed;

  Future<void> chooseStrategy(WidgetTester tester) async {
    await tap(tester, find.text(Strings.newBotPermission));
    await tap(tester, find.byType(DropdownButtonFormField<String>).last);
    await tap(tester, find.text('Slow trend · Version 2').last);
  }

  Future<void> fill(WidgetTester tester, {required String capital, required String loss}) async {
    await tester.enterText(find.widgetWithText(TextField, '${Strings.capital} (INR)'), capital);
    await tester.enterText(find.widgetWithText(TextField, '${Strings.largestLoss} (INR)'), loss);
    await tester.pump();
  }

  Future<void> pickInstrument(WidgetTester tester) async {
    await tester.pump(const Duration(milliseconds: 500));
    await settle(tester);
    await tap(tester, find.text('RELIANCE').last);
  }

  testWidgets('V3-13.07: exactly the bounds entered are proposed, and approving is a separate step', (tester) async {
    final server = await open(tester);
    await chooseStrategy(tester);
    await pickInstrument(tester);
    expect(propose(tester), isNull);
    await fill(tester, capital: '25,000.50', loss: '1000');
    await tap(tester, find.text(Strings.proposePermission));

    final sent = proposals(server).single;
    expect(sent['strategy_version_ids'], [versionId]);
    expect(sent['instrument_ids'], [relianceId]);
    expect(sent['mode'], 'PAPER');
    expect(sent['max_capital'], {'amount': '25000.50', 'currency': 'INR'});
    expect(sent['max_loss'], {'amount': '1000', 'currency': 'INR'});
    final days = DateTime.parse(sent['expires_at'] as String).difference(DateTime.now()).inDays;
    expect(days, inInclusiveRange(29, 31));

    // The review of the proposed bounds is open; nothing is approved yet.
    expect(find.text(Strings.approveIntro), findsOneWidget);
    expect(server.calls('/approve'), isEmpty);
    await tap(tester, find.widgetWithText(FilledButton, Strings.approveMandate));
    expect(server.calls('/approve'), hasLength(1));
    expect(find.text(Strings.mandateStatus(.APPROVED)), findsOneWidget);
  });

  testWidgets('a loss limit above the capital is caught before it is sent', (tester) async {
    await open(tester);
    await chooseStrategy(tester);
    await pickInstrument(tester);
    await fill(tester, capital: '1000', loss: '1000.01');
    expect(find.text(Strings.lossWithinCapital), findsOneWidget);
    expect(propose(tester), isNull);
    await fill(tester, capital: '1000', loss: '1000.00');
    expect(propose(tester), isNotNull);
  });

  testWidgets('in an organisation the proposer is not sent on to approve their own', (tester) async {
    await open(tester, roles: ['TENANT_ADMIN']);
    await chooseStrategy(tester);
    await pickInstrument(tester);
    await fill(tester, capital: '1000', loss: '100');
    await tap(tester, find.text(Strings.proposePermission));
    expect(find.text(Strings.approveIntro), findsNothing);
    expect(find.text(Strings.mandateStatus(.PROPOSED)), findsOneWidget);
    expect(find.text(Strings.review), findsNothing);
  });

  testWidgets('no answer is not taken as proposed, and trying again repeats the same request', (tester) async {
    final server = await open(tester);
    await chooseStrategy(tester);
    await pickInstrument(tester);
    await fill(tester, capital: '1000', loss: '100');
    server.dropOnce.add('POST /v1/mandates');
    await tap(tester, find.text(Strings.proposePermission));
    expect(find.text(Strings.approveIntro), findsNothing);
    await tap(tester, find.text(Strings.proposePermission));
    final keys = {
      for (final r in server.calls('/v1/mandates'))
        if (r.method == 'POST') r.headers['idempotency-key'],
    };
    expect(keys, hasLength(1));
    expect(find.text(Strings.approveIntro), findsOneWidget);
  });

  testWidgets('a suspended strategy, or one without a saved version, is not offered', (tester) async {
    await open(
      tester,
      strategies: [
        strategyJson(status: 'SUSPENDED'),
        strategyJson(saved: false),
      ],
    );
    await tap(tester, find.text(Strings.newBotPermission));
    expect(find.text(Strings.noVersionForBot), findsOneWidget);
    expect(propose(tester), isNull);
  });

  testWidgets('a role that cannot trade is not offered the form', (tester) async {
    await open(tester, roles: ['RISK_OFFICER']);
    expect(find.text(Strings.noBot), findsOneWidget);
    expect(find.text(Strings.newBotPermission), findsNothing);
  });
}
