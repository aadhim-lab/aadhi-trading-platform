// V3-02.02, client side: a person's own records are never passed off as the exchange's, and a
// calendar date is the same day everywhere.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const path = '/v1/markets/corporate-actions';

Map<String, dynamic> actionJson(String type, {String id = 'cact_1', String origin = 'USER_RECORDED'}) => {
  'corporate_action_id': id,
  'instrument_id': relianceId,
  'type': type,
  'ex_date': '2026-07-14',
  'ratio_new': type == 'DIVIDEND' ? null : 5,
  'ratio_old': type == 'DIVIDEND' ? null : 1,
  'factor_numerator': 5,
  'factor_denominator': 1,
  'cash_per_share': type == 'DIVIDEND' ? '12.50' : null,
  'currency': 'INR',
  'note': null,
  'origin': origin,
  'data_source': origin == 'SCHEDULED' ? 'SYNTHETIC' : 'USER_HISTORY',
  'simulated': origin == 'SCHEDULED',
  'recorded_at': null,
};

void main() {
  late List<Map<String, dynamic>> listed;

  Future<FakeServer> open(WidgetTester tester, {required bool ownRecords}) async {
    tester.view.physicalSize = const Size(400, 3000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    if (ownRecords) {
      t.server.answers['/v1/markets/instruments/$relianceId'] = (_) => {
        ...instrumentJson(),
        'data_source': 'USER_HISTORY',
      };
    }
    t.server.answers[path] = (_) => {'items': listed};
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.markets);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  test('a calendar date keeps its day in every time zone', () {
    expect(Strings.day(DateTime.parse('2026-07-14')), '2026-07-14');
    expect(Strings.day(DateTime.parse('2026-07-14T00:00:00Z')), '2026-07-14');
  });

  testWidgets('V3-02.02: the simulated schedule is shown and cannot be changed', (tester) async {
    listed = [actionJson('DIVIDEND', origin: 'SCHEDULED')];
    await open(tester, ownRecords: false);
    expect(find.text(Strings.corporateActionsScheduled), findsOneWidget);
    expect(find.text('Dividend: 12.50 INR for each share'), findsOneWidget);
    expect(find.text('Ex-date 2026-07-14'), findsOneWidget);
    expect(find.text(Strings.recordCorporateAction), findsNothing);
    expect(find.text(Strings.remove), findsNothing);
  });

  testWidgets('V3-02.02: a split from a statement is recorded and marked as not checked', (tester) async {
    listed = [];
    final server = await open(tester, ownRecords: true);
    server.answers['POST $path'] = (_) {
      listed = [actionJson('SPLIT')];
      return listed.single;
    };
    expect(find.text(Strings.corporateActionsOwn), findsOneWidget);
    await tap(tester, find.text(Strings.recordCorporateAction));
    await tester.enterText(find.widgetWithText(TextField, Strings.sharesAfterSplit), '5');
    await tester.enterText(find.widgetWithText(TextField, Strings.sharesBeforeSplit), '0');
    await tester.pump();
    expect(find.text(Strings.wholeSharesOnly), findsOneWidget);
    await tester.enterText(find.widgetWithText(TextField, Strings.sharesBeforeSplit), '1');
    await tap(tester, find.text(Strings.anyDay));
    await tester.tap(find.text('OK'));
    await tester.pumpAndSettle();
    await tap(tester, find.text(Strings.save));
    final sent = server.calls(path).where((r) => r.method == 'POST').single;
    final body = jsonDecode(sent.body) as Map<String, dynamic>;
    expect((body['type'], body['ratio_new'], body['ratio_old'], body['cash_per_share']), ('SPLIT', 5, 1, null));
    expect(body['ex_date'], matches(RegExp(r'^\d{4}-\d\d-\d\d$')));
    expect(sent.headers['idempotency-key'], isNotEmpty);
    expect(find.text('Split: 1 become 5'), findsOneWidget);
    expect(find.text(Strings.recordedByPerson), findsOneWidget);
  });

  testWidgets('a record the server keeps is not shown as removed', (tester) async {
    listed = [actionJson('BONUS')];
    final server = await open(tester, ownRecords: true);
    server.answers['DELETE $path/cact_1'] = (_) => {};
    await tap(tester, find.text(Strings.remove));
    await tester.pumpAndSettle();
    await tap(tester, find.widgetWithText(TextButton, Strings.remove).last);
    await tester.pumpAndSettle();
    expect(server.calls('$path/cact_1').single.method, 'DELETE');
    expect(find.text('Bonus: 5 free for every 1 held'), findsOneWidget);
    expect(find.text(Strings.notYoursToRemove), findsOneWidget);
  });
}
