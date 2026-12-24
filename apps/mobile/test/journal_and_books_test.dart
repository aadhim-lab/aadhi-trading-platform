// V3-29.06, V3-27.05 and V3-02.02, client side: a person's own notes, whether the ledger's
// books agree with a finished order, and what splits and dividends did to an account.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/journal.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const orderId = 'ord_01jg2m4t6y8a0c2e4g6j8m0p2r';

void main() {
  final brand = loadBrand();

  Future<FakeServer> open(WidgetTester tester, String section, void Function(FakeServer) arrange) async {
    // Tall enough for a whole screen, so finding text needs no scrolling.
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, section);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Future<FakeServer> openOrder(WidgetTester tester, void Function(FakeServer) arrange) async {
    final server = await open(tester, Strings.trade, (s) {
      s.orders = [orderJson(filled: '10', state: 'FILLED')];
      arrange(s);
    });
    await tap(tester, find.text('Buy 10 RELIANCE'));
    return server;
  }

  Finder field(String label) => find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == label);
  Finder dialogButton(String label) =>
      find.descendant(of: find.byType(AlertDialog), matching: find.widgetWithText(TextButton, label));

  test('typed tags become the labels the ledger accepts', () {
    expect(NoteFormScreen.readTags(' Breakout, late  entry,,breakout '), ['breakout', 'late-entry']);
    expect(NoteFormScreen.tagProblem(['breakout', 'late-entry']), isNull);
    expect(NoteFormScreen.tagProblem(['why?']), Strings.notATag('why?'));
    expect(NoteFormScreen.tagProblem(['a' * 25]), isNotNull);
    expect(NoteFormScreen.tagProblem([for (var i = 0; i < 11; i++) 't$i']), Strings.tooManyTags);
  });

  testWidgets('V3-29.06: a note on an order is written about that order and shown', (tester) async {
    final server = await openOrder(tester, (_) {});
    expect(find.text(Strings.noNotesOnOrder), findsOneWidget);
    await tap(tester, find.text(Strings.writeNote));
    await tester.enterText(field(Strings.note), '  Bought the breakout.  ');
    await tester.enterText(field(Strings.tags), 'Late entry');
    await tester.pump();
    await tap(tester, find.widgetWithText(FilledButton, Strings.save));
    final sent = server.calls('/v1/journal/notes').singleWhere((r) => r.method == 'POST');
    final body = jsonDecode(sent.body) as Map<String, dynamic>;
    expect(body['order_id'], orderId);
    expect(body['instrument_id'], relianceId);
    expect(body['text'], 'Bought the breakout.');
    expect(body['tags'], ['late-entry']);
    expect(find.text('Bought the breakout.'), findsOneWidget);
    expect(find.text('#late-entry'), findsOneWidget);
  });

  testWidgets('V3-29.06: only the author is offered to change or remove a note', (tester) async {
    final server = await open(tester, Strings.portfolio, (s) {
      s.notes = [
        noteJson(text: 'Mine', tags: ['breakout']),
        noteJson(id: 'jnl_2', text: 'Theirs', author: 'usr_01jg2m4t6y8a0c2e4g6j8m0p99', orderId: orderId),
      ];
    });
    expect(find.textContaining(Strings.bySomeoneElse), findsOneWidget);
    expect(find.text(Strings.change), findsOneWidget);
    expect(find.text(Strings.seeOrder), findsOneWidget);

    await tap(tester, find.text('#breakout'));
    expect(find.text('Theirs'), findsNothing);
    await tap(tester, find.text(Strings.allNotes));
    expect(find.text('Theirs'), findsOneWidget);

    await tap(tester, find.text(Strings.remove));
    await tap(tester, dialogButton(Strings.keep));
    expect(server.notes, hasLength(2));
    await tap(tester, find.text(Strings.remove));
    await tap(tester, dialogButton(Strings.remove));
    expect(find.text('Mine'), findsNothing);
    expect(find.text('Theirs'), findsOneWidget);
  });

  testWidgets('V3-29.06: a change made to an older version is refused and says so', (tester) async {
    final server = await open(tester, Strings.portfolio, (s) => s.notes = [noteJson(text: 'First')]);
    await tap(tester, find.text(Strings.change));
    server.notes = [
      {...noteJson(text: 'Second'), 'version': 2},
    ];
    await tester.enterText(field(Strings.note), 'Third');
    await tester.pump();
    await tap(tester, find.widgetWithText(FilledButton, Strings.save));
    expect(find.text(Strings.noteChangedSince), findsOneWidget);
    expect(server.notes.single['text'], 'Second');
    await tap(tester, find.byType(BackButton));
    expect(find.text('Second'), findsOneWidget);
  });

  testWidgets('V3-27.05: a difference between an order and the books is shown, never smoothed over', (tester) async {
    await openOrder(tester, (s) => s.reconciliations = [reconciliationJson(cashFound: '-24500.00')]);
    expect(find.text(Strings.ledgerDiffers), findsOneWidget);
    expect(find.text(Strings.ledgerAgrees), findsNothing);
    expect(find.text('Expected -24531.90, found -24500.00.'), findsOneWidget);
    expect(find.text('A charge is missing.'), findsOneWidget);
    expect(find.text(Strings.booksNotAdjusted), findsOneWidget);
  });

  testWidgets('V3-27.05: the comparison of a filled order is waited for, a few times only', (tester) async {
    final server = await openOrder(tester, (s) => s.reconciliations = []);
    expect(find.text(Strings.booksNotCompared), findsOneWidget);
    server.reconciliations = [reconciliationJson()];
    await tester.pump(const Duration(seconds: 3));
    await settle(tester);
    expect(find.text(Strings.ledgerAgrees), findsOneWidget);
    final reads = server.calls('/reconciliations').length;
    await tester.pump(const Duration(seconds: 30));
    expect(server.calls('/reconciliations'), hasLength(reads));
  });

  testWidgets('V3-27.05: an order the ledger never compares is not asked about for ever', (tester) async {
    final server = await openOrder(tester, (s) => s.reconciliations = []);
    for (var i = 0; i < 12; i++) {
      await tester.pump(const Duration(seconds: 3));
      await settle(tester);
    }
    expect(server.calls('/reconciliations'), hasLength(6));
    expect(find.text(Strings.booksNotCompared), findsOneWidget);
  });

  testWidgets('V3-02.02: what a split and a dividend did is shown, with what is not known', (tester) async {
    Map<String, dynamic> action(String id, String type, String day, String before, String after, String left) => {
      'corporate_action_id': id,
      'type': type,
      'ex_date': day,
      'quantity_before': before,
      'quantity_after': after,
      'fraction_not_carried': left,
      'cash': type == 'DIVIDEND' ? {'amount': '-120.00', 'currency': 'INR'} : null,
    };
    final server = await open(tester, Strings.portfolio, (s) {
      s.portfolio = importedPortfolioJson();
      s.positions = [
        {
          ...positionJson(valued: false, simulated: false),
          'dividends': {'amount': '-120.00', 'currency': 'INR'},
          'adjustments': [
            action('coa_1', 'BONUS', '2026-06-01', '3', '4', '0.5'),
            action('coa_2', 'DIVIDEND', '2026-07-01', '4', '4', '0'),
          ],
        },
      ];
    });
    expect(server.calls('/positions').map((r) => r.url.queryParameters['include_closed']), contains('true'));
    expect(find.text(Strings.adjustmentsImported), findsOneWidget);
    expect(find.text('${Strings.dividendsBeforeTax}: 120.00 INR owed'), findsOneWidget);
    expect(find.text('2026-07-01 Dividend: 120.00 INR owed on 4 held'), findsOneWidget);
    expect(find.textContaining('2026-06-01 Bonus: quantity went from 3 to 4. 0.5 of a share'), findsOneWidget);
  });
}
