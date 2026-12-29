// WP-18, importing trade history: nothing is added before it is confirmed, a lost answer never
// opens a second account or a second import, and opened screens are covered by the app lock.
import 'dart:convert';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/imports/import_flow.dart';
import 'package:aadhi_mobile/src/imports/tradebook_picker.dart';
import 'package:aadhi_mobile/src/screens/import_trades.dart';
import 'package:aadhi_mobile/src/screens/markets.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:crypto/crypto.dart' show sha256;
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();
  late FakePicker picker;

  Future<({SessionController session, FakeServer server, FakeDeviceAuth auth})> open(
    WidgetTester tester, {
    void Function(FakeServer)? arrange,
    bool appLock = false,
    DateTime Function()? clock,
  }) async {
    picker = FakePicker();
    final t = buildSession(signedIn: true, appLock: appLock, clock: clock);
    arrange?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: picker));
    await tester.runAsync(t.session.restore);
    if (appLock) await tester.runAsync(() => t.session.unlock('Unlock'));
    await settle(tester);
    return (session: t.session, server: t.server, auth: t.auth);
  }

  Future<void> tap(WidgetTester tester, String label) async {
    // A list builds only what is near the screen, so scroll down to what is not there yet.
    if (find.text(label).evaluate().isEmpty) {
      final list = find.descendant(of: find.byType(ListView).last, matching: find.byType(Scrollable)).first;
      await tester.scrollUntilVisible(find.text(label), 100, scrollable: list);
    }
    await tester.ensureVisible(find.text(label).last);
    await tester.pumpAndSettle();
    await tester.tap(find.text(label).last);
    await settle(tester);
  }

  Future<void> openImport(WidgetTester tester) async {
    await openSection(tester, Strings.accounts);
    await tap(tester, Strings.importTrades);
  }

  testWidgets('a file is previewed, added only when confirmed, and its account opens in the portfolio', (tester) async {
    final t = await open(tester, arrange: (s) => s.portfolio = importedPortfolioJson());
    await openImport(tester);
    expect(find.text(Strings.importIntro), findsOneWidget);
    await tap(tester, Strings.chooseFile);
    expect(find.text('tradebook-EQ.csv'), findsOneWidget);
    await tap(tester, Strings.readTheFile);

    // The new account is not in the first token, so the token is renewed once.
    expect(t.server.calls('/v1/auth/refresh'), hasLength(1));
    expect(find.text(Strings.importCheck), findsOneWidget);
    expect(find.text('Add 3 trades'), findsOneWidget);
    expect(t.server.calls('/confirm'), isEmpty);
    final upload = t.server.calls('/v1/imports').last;
    expect(upload.body, contains('filename="tradebook-EQ.csv"'));
    expect(upload.body, contains('RELIANCE,INE002A01018'));
    expect(upload.body, contains(importedAccountId));
    // The file was announced first, by its size and hash, and is sent with that token (V3-28.06).
    final sent = RegExp(r'filename=[^\r]*\r\n\r\n(.*?)\r\n--', dotAll: true).firstMatch(upload.body)!.group(1)!;
    final announced = jsonDecode(t.server.calls('/v1/imports/upload-sessions').last.body) as Map<String, dynamic>;
    expect(announced['file_bytes'], utf8.encode(sent).length);
    expect(announced['file_sha256'], sha256.convert(utf8.encode(sent)).toString());
    expect(upload.body, contains('one-upload'));

    await tap(tester, 'Add 3 trades');
    expect(t.server.calls('/confirm'), hasLength(1));
    expect(find.text(Strings.importFinished), findsOneWidget);
    expect(find.text('3 trades were added to the account.'), findsOneWidget);

    await tap(tester, Strings.checkup);
    await tester.pumpAndSettle();
    expect(t.server.calls('/v1/accounts/$importedAccountId/trade-checkup'), hasLength(1));
    await tester.pageBack();
    await tester.pumpAndSettle();

    await tap(tester, Strings.seePortfolio);
    expect(find.byType(ImportTradesScreen), findsNothing);
    expect(t.server.calls('/portfolio').last.url.path, contains(importedAccountId));
  });

  testWidgets('answers lost on the way: trying again opens no second account and no second import', (tester) async {
    final t = await open(tester, arrange: (s) => s.loseAnswerOnce.addAll(['/v1/accounts', '/v1/imports']));
    await openImport(tester);
    await tap(tester, Strings.chooseFile);
    await tap(tester, Strings.readTheFile); // the account's answer is lost
    expect(find.text(Strings.importCheck), findsNothing);
    await tap(tester, Strings.readTheFile); // the import's answer is lost
    expect(find.text(Strings.importCheck), findsNothing);
    await tap(tester, Strings.readTheFile);
    expect(find.text(Strings.importCheck), findsOneWidget);
    expect(t.server.opened, hasLength(1));
    expect(t.server.uploads, hasLength(1));
    for (final key in [...t.server.opened.keys, ...t.server.uploads]) {
      expect(key, matches(RegExp(r'^[A-Za-z0-9_\-:.]{16,128}$')));
    }
  });

  testWidgets('a file of another broker is read once the person says which column is which (V3-28.01)', (tester) async {
    final t = await open(
      tester,
      arrange: (s) => s.importJob = {
        ...importJobJson(
          issues: [
            {'row': 4, 'kind': 'AMBIGUOUS_TIMESTAMP', 'message': 'No time of day.'},
          ],
        ),
        'source': 'GENERIC_CSV',
        'mapping': {
          'broker': 'Example Securities',
          'header_row': 3,
          'columns': [
            {'field': 'TRADE_DATE', 'column': 1, 'name': 'Date'},
            {'field': 'SYMBOL', 'column': 2, 'name': 'Scrip'},
            {'field': 'SIDE', 'column': 3, 'name': 'Buy/Sell'},
            {'field': 'QUANTITY', 'column': 4, 'name': 'Qty'},
            {'field': 'PRICE', 'column': 5, 'name': 'Net rate'},
          ],
          'exchange': 'NSE',
          'date_order': 'DAY_FIRST',
          'time_zone': 'Asia/Kolkata',
        },
        'unmapped_symbols': ['NEWCO'],
        'sample': [
          {
            'row': 4,
            'symbol': 'RELIANCE',
            'exchange': 'NSE',
            'side': 'BUY',
            'quantity': '10',
            'price': {'amount': '2331.50', 'currency': 'INR'},
            'executed_at': '2026-11-02T18:30:00Z',
          },
        ],
      },
    );
    Future<void> pick(String label, String option) async {
      final field = find.ancestor(of: find.text(label), matching: find.byType(InputDecorator)).first;
      await tester.ensureVisible(field);
      await tester.pumpAndSettle();
      await tester.tap(field);
      await tester.pumpAndSettle();
      await tester.tap(find.text(option).last);
      await settle(tester);
    }

    Future<void> type(String label, String text) async {
      final field = find.widgetWithText(TextField, label);
      if (field.evaluate().isEmpty) {
        final list = find.descendant(of: find.byType(ListView).last, matching: find.byType(Scrollable)).first;
        await tester.scrollUntilVisible(field, 100, scrollable: list);
      }
      await tester.enterText(field, text);
      await tester.pumpAndSettle();
    }

    await openImport(tester);
    await pick(Strings.broker, Strings.anotherBroker);
    expect(find.text(Strings.defaultHistoryName), findsOneWidget);
    await tap(tester, Strings.chooseFile);
    await tap(tester, Strings.readTheFile);
    expect(find.text(Strings.whichColumn), findsOneWidget);
    expect(t.server.opened, isEmpty, reason: 'nothing is opened before the columns are known');
    bool ready() =>
        tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.readTheTrades)).onPressed != null;
    expect(
      find.text('Still needed: the broker, price of one, in rupees, the exchange, how the dates are written.'),
      findsOneWidget,
    );
    await type(Strings.brokerName, 'Example Securities');
    await type(Strings.everyExchange, 'nse');
    await pick(Strings.importField(api.ImportField.PRICE), 'Qty');
    expect(find.text(Strings.columnTwice), findsOneWidget);
    await pick(Strings.importField(api.ImportField.PRICE), 'Net rate');
    expect(ready(), isFalse, reason: 'the dates can be read two ways');
    await pick(Strings.dateOrder, Strings.dayFirst);
    expect(ready(), isTrue);
    await tap(tester, Strings.readTheTrades);

    expect(find.text(Strings.importCheck), findsOneWidget);
    expect(find.text(Strings.undatedRows(1)), findsOneWidget);
    var upload = t.server.calls('/v1/imports').last.body;
    expect(upload, contains('GENERIC_CSV'));
    expect(upload, contains('"broker":"Example Securities"'));
    expect(upload, contains('"exchange":"NSE"'));
    expect(upload, contains('"date_order":"DAY_FIRST"'));
    expect(upload, contains('{"field":"PRICE","column":5,"name":"Net rate"}'));

    // A share the list does not know by this name is found by its ISIN.
    await type(Strings.isinOf('NEWCO'), 'INE000A01018');
    await tap(tester, Strings.readAgain);
    upload = t.server.calls('/v1/imports').last.body;
    expect(upload, contains('"isins":{"NEWCO":"INE000A01018"}'));
    expect(upload, contains('{"field":"PRICE","column":5,"name":"Net rate"}'));
    expect(t.server.opened, hasLength(1));
    await tester.drag(find.byType(ListView).last, const Offset(0, 3000));
    await tester.pumpAndSettle();
    await tap(tester, Strings.changeColumns);
    expect(find.text('Example Securities'), findsOneWidget);
    await tap(tester, Strings.readTheTrades);
    await tap(tester, 'Add 3 trades');
    expect(find.text(Strings.importFinished), findsOneWidget);
  });

  testWidgets('an unsuitable file is refused on the phone and never sent', (tester) async {
    final t = await open(tester);
    await openImport(tester);
    for (final (next, message) in [
      (tradebook(name: 'holdings.pdf'), Strings.wrongFileType),
      (tradebook(text: ''), Strings.emptyFile),
      (const PickFailure(FileProblem.tooLarge), Strings.fileTooLarge),
      (const PickFailure(FileProblem.unreadable), Strings.fileUnreadable),
    ]) {
      picker.next = next;
      await tester.tap(find.byIcon(Icons.folder_open));
      await settle(tester);
      expect(find.text(message), findsOneWidget);
      expect(tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.readTheFile)).onPressed, isNull);
    }
    expect(t.server.calls('/v1/imports'), isEmpty);
    expect(t.server.opened, isEmpty);
  });

  test('an account keeps the name of a broker in short form', () {
    expect(brokerCode('Example Securities (India) Ltd.'), 'example_securities_india_ltd');
    expect(brokerCode('5paisa'), 'paisa');
    expect(brokerCode('A very long name of a broker in Mumbai'), 'a_very_long_name_of_a_broker_in');
    expect(brokerCode('एक दलाल'), isNull);
  });

  test('the size limit is exactly the 10 MB the import service allows', () {
    const limit = PickedTradebook.maxBytes;
    expect(limit, 10 * 1024 * 1024);
    expect(PickedTradebook.problemWith(name: 'T.CSV', size: limit), isNull);
    expect(PickedTradebook.problemWith(name: 'T.xlsx', size: limit + 1), FileProblem.tooLarge);
  });

  testWidgets('an existing imported account is offered even when it is on a later page', (tester) async {
    final t = await open(
      tester,
      arrange: (s) => s.accounts = [
        accountJson(name: 'One'),
        {...accountJson(name: 'Two'), 'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2t'},
        importedAccountJson(name: 'My history'),
      ],
    );
    await openImport(tester);
    expect(find.text('My history'), findsOneWidget);
    expect(find.text(Strings.newAccountName), findsNothing);
    await tap(tester, Strings.chooseFile);
    await tap(tester, Strings.readTheFile);
    expect(find.text(Strings.importCheck), findsOneWidget);
    expect(t.server.opened, isEmpty);
  });

  testWidgets('a file with nothing new offers nothing to add, and rows left out are listed', (tester) async {
    await open(
      tester,
      arrange: (s) => s.importJob = importJobJson(
        added: 0,
        duplicateOf: 'imp_01jg2m4t6y8a0c2e4g6j8m0p2s',
        issues: [
          {'row': 4, 'kind': 'UNMAPPED_INSTRUMENT', 'message': 'XYZ is not in the instrument list.'},
        ],
      ),
    );
    await openImport(tester);
    await tap(tester, Strings.chooseFile);
    await tap(tester, Strings.readTheFile);
    expect(find.text(Strings.sameFile), findsOneWidget);
    expect(tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.nothingNew)).onPressed, isNull);
    await tester.scrollUntilVisible(find.text('Row 4'), 100, scrollable: find.byType(Scrollable).last);
    expect(find.text('Instrument not recognised'), findsOneWidget);
    expect(find.text('XYZ is not in the instrument list.'), findsOneWidget);
  });

  testWidgets('a rejected file says why and cannot be added', (tester) async {
    await open(
      tester,
      arrange: (s) => s.importJob = importJobJson(
        status: 'REJECTED',
        added: 0,
        issues: [
          {'row': 0, 'kind': 'MISSING_FIELD', 'message': 'The column trade_id is missing.'},
        ],
      ),
    );
    await openImport(tester);
    await tap(tester, Strings.chooseFile);
    await tap(tester, Strings.readTheFile);
    expect(find.text(Strings.importRejected), findsOneWidget);
    expect(find.text('The column trade_id is missing. ${Strings.nothingAdded}'), findsOneWidget);
    expect(find.byType(FilledButton), findsNothing);
  });

  void leaveAndReturn(WidgetTester tester, {required void Function() whileAway}) {
    for (final state in [AppLifecycleState.inactive, AppLifecycleState.hidden, AppLifecycleState.paused]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    whileAway();
    for (final state in [AppLifecycleState.hidden, AppLifecycleState.inactive, AppLifecycleState.resumed]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
  }

  testWidgets('the app lock covers a screen opened from the workspace', (tester) async {
    var now = DateTime.utc(2026, 12, 23, 10);
    final t = await open(tester, appLock: true, clock: () => now);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.markets));
    await settle(tester);
    await tap(tester, 'RELIANCE');
    expect(find.byType(InstrumentScreen), findsOneWidget);
    t.auth.ownerPresent = false;
    leaveAndReturn(tester, whileAway: () => now = now.add(const Duration(hours: 1)));
    await settle(tester);
    expect(t.session.status, SessionStatus.locked);
    expect(find.byType(InstrumentScreen), findsNothing);
  });

  testWidgets('when the session ends, a screen opened from the workspace goes with it', (tester) async {
    final t = await open(tester);
    await openImport(tester);
    expect(find.byType(ImportTradesScreen), findsOneWidget);
    await tester.runAsync(t.session.signOut);
    await settle(tester);
    expect(find.byType(ImportTradesScreen), findsNothing);
  });

  testWidgets('the Android back button closes the opened screen, not the app', (tester) async {
    await open(tester);
    await openImport(tester);
    await tester.binding.handlePopRoute();
    await settle(tester);
    expect(find.byType(ImportTradesScreen), findsNothing);
    expect(find.text(Strings.importTrades), findsOneWidget); // back on Accounts
  });

  testWidgets('the workspace redraws when the session changes', (tester) async {
    final t = await open(tester);
    expect(find.text('Asha Rao'), findsOneWidget);
    t.server.me['user'] = {...t.server.me['user'] as Map<String, dynamic>, 'display_name': 'Asha R. Rao'};
    await tester.runAsync(t.session.refresh);
    await settle(tester);
    expect(find.text('Asha R. Rao'), findsOneWidget);
  });
}
