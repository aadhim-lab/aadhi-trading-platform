// The control service opens accounts and enforces the rules; these tests prove that the phone
// opens a paper account once, with exactly the simulated cash typed.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/new_account.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();

  Future<FakeServer> open(WidgetTester tester, {void Function(FakeServer)? arrange, List<String>? roles}) async {
    tester.view.physicalSize = const Size(900, 3000);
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

  Future<void> tap(WidgetTester tester, String label) async {
    await tester.tap(find.ancestor(of: find.text(label), matching: find.bySubtype<ButtonStyleButton>()));
    await settle(tester);
  }

  Future<void> enter(WidgetTester tester, String label, String text) async {
    await tester.enterText(find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == label), text);
    await tester.pump();
  }

  bool enabled(WidgetTester tester) =>
      tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.createAccount)).onPressed != null;
  List<Object?> sent(FakeServer server) => [
    for (final r in server.calls('/v1/accounts'))
      if (r.method == 'POST') jsonDecode(r.body),
  ];

  testWidgets('a paper account is opened with exactly the cash typed, and appears in the list', (tester) async {
    final server = await open(tester);
    await openSection(tester, Strings.accounts);
    await tap(tester, Strings.newPaperAccount);
    expect(enabled(tester), isFalse); // it needs a name
    await enter(tester, Strings.name, '  Swing trades ');
    await enter(tester, Strings.startingCash, '2,50,000.50');
    await tap(tester, Strings.createAccount);
    expect(sent(server), [
      {
        'name': 'Swing trades',
        'kind': 'PAPER',
        'broker': null,
        'base_currency': 'INR',
        'starting_cash': {'amount': '250000.50', 'currency': 'INR'},
      },
    ]);
    expect(find.byType(NewPaperAccountScreen), findsNothing);
    expect(find.text('Swing trades'), findsOneWidget);
  });

  testWidgets('a lost answer: trying again opens no second account', (tester) async {
    final server = await open(tester, arrange: (s) => s.loseAnswerOnce.add('/v1/accounts'));
    await openSection(tester, Strings.accounts);
    await tap(tester, Strings.newPaperAccount);
    await enter(tester, Strings.name, 'Swing trades');
    await tap(tester, Strings.createAccount);
    expect(find.byType(NewPaperAccountScreen), findsOneWidget);
    await tap(tester, Strings.createAccount);
    expect(find.text('Swing trades'), findsOneWidget);
    expect(server.opened, hasLength(1));
  });

  testWidgets('cash the currency cannot hold is not sent', (tester) async {
    await open(tester);
    await openSection(tester, Strings.accounts);
    await tap(tester, Strings.newPaperAccount);
    await enter(tester, Strings.name, 'Swing trades');
    await enter(tester, Strings.startingCash, '10.005');
    expect(find.text(Strings.decimalPlaces('INR', 2)), findsOneWidget);
    expect(enabled(tester), isFalse);
    await enter(tester, Strings.startingCash, '0');
    expect(find.text(Strings.positiveNumber), findsOneWidget);
    expect(enabled(tester), isFalse);
  });

  testWidgets('Trade offers a paper account when there is none, then trades on it', (tester) async {
    await open(tester, arrange: (s) => s.accounts = []);
    await openSection(tester, Strings.trade);
    expect(find.text(Strings.noPaperAccount), findsOneWidget);
    await tap(tester, Strings.newPaperAccount);
    await enter(tester, Strings.name, 'Swing trades');
    await tap(tester, Strings.createAccount);
    expect(find.text(Strings.noPaperAccount), findsNothing);
    expect(find.text(Strings.newOrder), findsOneWidget);
  });

  testWidgets('a role that may not open accounts is not offered one', (tester) async {
    await open(tester, roles: ['RISK_OFFICER'], arrange: (s) => s.accounts = []);
    await openSection(tester, Strings.trade);
    expect(find.text(Strings.newPaperAccount), findsNothing);
    await openSection(tester, Strings.accounts);
    expect(find.text(Strings.newPaperAccount), findsNothing);
  });
}
