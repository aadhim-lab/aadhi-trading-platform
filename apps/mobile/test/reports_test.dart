// V3-12.06 and V3-04.09, client side: reports are made by the server and handed on unchanged.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const reportId = 'rpt_01jg2m4t6y8a0c2e4g6j8m0p2r';
const paperId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
const filePath = '/v1/reports/$reportId/content';
const file = {'rows': <Object>[], 'note': 'gain “₹1,200”'};

Map<String, dynamic> reportJson({
  String status = 'READY',
  bool kept = true,
  String? account = paperId,
  String? from,
  String? to,
}) => {
  'report_id': reportId,
  'kind': 'PNL',
  'format': 'JSON',
  'account_id': account,
  'from': from,
  'to': to,
  'row_count': 2,
  'content_sha256': 'a' * 64,
  'schema': 'aadhi.report.pnl/v1',
  'status': status,
  'download_url': kept && status == 'READY' ? filePath : null,
  'expires_at': '2026-12-24T09:30:00Z',
  'created_at': '2026-12-23T09:30:00Z',
  'simulated': true,
};

void main() {
  late FakeSharer sharer;

  Future<FakeServer> start(WidgetTester tester, {List<Map<String, dynamic>> reports = const []}) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    sharer = FakeSharer();
    final t = buildSession(signedIn: true);
    t.server.answers['/v1/reports'] = (_) => {...reportJson(), 'items': reports};
    t.server.answers[filePath] = (_) => file;
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker(), sharer: sharer));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.reports);
    return t.server;
  }

  List<Map<String, dynamic>> asked(FakeServer server) => [
    for (final call in server.calls('/v1/reports'))
      if (call.method == 'POST') jsonDecode(call.body) as Map<String, dynamic>,
  ];

  Future<void> pickDay(WidgetTester tester, String label, String day) async {
    await tester.tap(find.byKey(ValueKey(label)));
    await settle(tester);
    await tester.tap(find.byIcon(Icons.edit_outlined));
    await settle(tester);
    await tester.enterText(find.descendant(of: find.byType(DatePickerDialog), matching: find.byType(TextField)), day);
    await tester.tap(find.text('OK'));
    await settle(tester);
  }

  testWidgets('a report covers whole days: its end is the midnight after the last day', (tester) async {
    final server = await start(tester);
    expect(find.text(Strings.noReports), findsOneWidget);
    await pickDay(tester, Strings.firstDay, '01/05/2026');
    await pickDay(tester, Strings.lastDay, '01/31/2026');
    expect(find.text('2026-01-05'), findsOneWidget);
    await tester.tap(find.text(Strings.makeTheReport));
    await settle(tester);
    final body = asked(server).single;
    expect(body['kind'], 'PNL');
    expect(body['format'], 'CSV');
    expect(body['account_id'], paperId);
    expect(DateTime.parse(body['from'] as String), DateTime.utc(2026, 1, 5));
    expect(DateTime.parse(body['to'] as String), DateTime.utc(2026, 2, 1));
  });

  testWidgets('days in the wrong order cannot be sent, and a day can be cleared', (tester) async {
    final server = await start(tester);
    await pickDay(tester, Strings.firstDay, '02/10/2026');
    await pickDay(tester, Strings.lastDay, '02/09/2026');
    expect(find.text(Strings.daysWrong), findsOneWidget);
    await tester.tap(find.text(Strings.makeTheReport));
    await settle(tester);
    expect(asked(server), isEmpty);
    await tester.tap(find.text(Strings.clearDay).first);
    await settle(tester);
    await tester.tap(find.text(Strings.makeTheReport));
    await settle(tester);
    expect(asked(server).single['from'], isNull);
  });

  testWidgets('a repeat after no answer is the same request; a new report later is not', (tester) async {
    final server = await start(tester);
    server.dropOnce.add('POST /v1/reports');
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.text(Strings.makeTheReport));
      await settle(tester);
    }
    final keys = [
      for (final call in server.calls('/v1/reports'))
        if (call.method == 'POST') call.headers['Idempotency-Key'],
    ];
    expect(keys[1], keys[0]);
    expect(keys[2], isNot(keys[0]));
  });

  testWidgets('a ready report is handed to the phone byte for byte', (tester) async {
    await start(
      tester,
      reports: [reportJson(from: '2026-01-05T00:00:00Z', to: '2026-02-01T00:00:00Z')],
    );
    expect(find.text('2026-01-05 to 2026-01-31, 2 lines'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsNWidgets(2));
    await tester.tap(find.text(Strings.saveOrSend));
    await settle(tester);
    expect(sharer.shared.single.bytes, utf8.encode(jsonEncode(file)));
    expect(sharer.shared.single.name, 'pnl-$reportId.json');
    expect(sharer.shared.single.type, 'application/json');
  });

  testWidgets('a failed download or share panel is said, and nothing is handed over', (tester) async {
    final server = await start(tester, reports: [reportJson()]);
    server.failing = {filePath};
    await tester.tap(find.text(Strings.saveOrSend));
    await settle(tester);
    expect(find.text('The server had a problem'), findsOneWidget);
    expect(sharer.shared, isEmpty);
    server.failing = {};
    sharer.broken = true;
    await tester.tap(find.text(Strings.saveOrSend));
    await settle(tester);
    expect(find.text(Strings.fileNotShared), findsOneWidget);
    expect(find.text('The server had a problem'), findsNothing);
  });

  testWidgets('an expired, unfinished or foreign report offers no file', (tester) async {
    await start(
      tester,
      reports: [
        reportJson(kept: false),
        reportJson(status: 'RUNNING', account: 'acc_01jg2m4t6y8a0c2e4g6j8m0p9z'),
      ],
    );
    expect(find.text(Strings.expired), findsOneWidget);
    expect(find.text('Being made'), findsOneWidget);
    expect(find.text(Strings.anotherAccount), findsOneWidget);
    expect(find.text(Strings.saveOrSend), findsNothing);
  });
}
