// V3-06.13, client side: what needs attention is shown with what it is about, and marking it
// as seen never makes a condition look over when it is not.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

Map<String, dynamic> alertJson(
  String id, {
  String kind = 'HALT',
  String severity = 'CRITICAL',
  String status = 'OPEN',
  String title = 'Trading is halted',
  String subject = 'HALT',
  int times = 1,
  String? seen,
}) => {
  'alert_id': 'alr_01jg2m4t6y8a0c2e4g6j8m0p$id',
  'kind': kind,
  'severity': severity,
  'status': status,
  'title': title,
  'detail': 'What happened, in the server’s words.',
  'reason_codes': <String>[],
  'account_id': null,
  'subject_type': subject,
  'subject_id': 'ord_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'occurrences': times,
  'first_at': '2026-12-23T10:00:00Z',
  'last_at': '2026-12-23T10:30:00Z',
  'resolved_at': status == 'RESOLVED' ? '2026-12-23T11:00:00Z' : null,
  'acknowledged_at': seen,
  'acknowledged_by': null,
  'simulated': true,
};

void main() {
  Future<FakeServer> open(WidgetTester tester, List<Map<String, dynamic>> alerts, {bool failing = false}) async {
    tester.view.physicalSize = const Size(900, 4000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.alerts = alerts;
    if (failing) t.server.failing = {'/v1/alerts'};
    // As the control service does it: a refusal ends when it is seen, a condition does not.
    for (final alert in alerts) {
      t.server.answers['POST /v1/alerts/${alert['alert_id']}/acknowledge'] = (_) {
        final condition = alert['kind'] == 'HALT' || alert['kind'] == 'UNKNOWN_ORDER';
        final seen = {
          ...alert,
          'acknowledged_at': '2026-12-23T10:45:00Z',
          if (!condition) ...{'status': 'RESOLVED', 'resolved_at': '2026-12-23T10:45:00Z'},
        };
        t.server.alerts = [for (final a in t.server.alerts) a['alert_id'] == alert['alert_id'] ? seen : a];
        return seen;
      };
    }
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  testWidgets('V3-06.13: the bell counts what nobody has seen, and is read again every 30 seconds', (tester) async {
    final server = await open(tester, [
      alertJson('2r'),
      alertJson('2s', seen: '2026-12-23T10:05:00Z'),
      alertJson('2t', status: 'RESOLVED'),
    ]);
    expect(find.byTooltip(Strings.alertsUnseen(1)), findsOneWidget);
    server.alerts = [...server.alerts, alertJson('2v')];
    await tester.pump(const Duration(seconds: 30));
    await settle(tester);
    expect(find.byTooltip(Strings.alertsUnseen(2)), findsOneWidget);
  });

  testWidgets('a bell that could not ask says so, and never looks like nothing is wrong', (tester) async {
    await open(tester, [], failing: true);
    expect(find.byTooltip(Strings.alertsUnknown), findsOneWidget);
    expect(find.text('?'), findsOneWidget);
  });

  testWidgets('V3-06.13: a halt marked as seen stays open, and the bell stops counting it', (tester) async {
    final server = await open(tester, [alertJson('2r')]);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(1)));
    expect(find.text('Trading is halted'), findsOneWidget);
    expect(find.text('What happened, in the server’s words.'), findsOneWidget);
    await tap(tester, find.text(Strings.markSeen));
    expect(server.calls('/acknowledge').single.headers['idempotency-key'], isNotEmpty);
    expect(find.text('Trading is halted'), findsOneWidget);
    expect(find.text(Strings.critical), findsOneWidget);
    expect(find.text(Strings.markSeen), findsNothing);
    expect(find.text('Seen 2026-12-23 10:45:00 UTC'), findsOneWidget);
    await tap(tester, find.byType(BackButton));
    expect(find.byTooltip(Strings.alerts), findsOneWidget);
  });

  testWidgets('a refusal that was seen leaves the open list and can be found under all', (tester) async {
    await open(tester, [
      alertJson(
        '2r',
        kind: 'RISK_REJECTED',
        severity: 'WARNING',
        title: 'An order was refused',
        subject: 'RISK_DECISION',
        times: 3,
      ),
    ]);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(1)));
    expect(find.text('3 times, from 2026-12-23 10:00:00 UTC to 2026-12-23 10:30:00 UTC'), findsOneWidget);
    await tap(tester, find.text(Strings.markSeen));
    expect(find.text(Strings.noOpenAlerts), findsOneWidget);
    await tap(tester, find.text(Strings.alertsAll));
    expect(find.text('An order was refused'), findsOneWidget);
    expect(find.text(Strings.alertOver), findsOneWidget);
  });

  testWidgets('V3-06.13: a reached price counts on the bell and is closed once seen', (tester) async {
    final server = await open(tester, [alertJson('2r')]);
    final notice = {
      'notice_id': 'pno_1',
      'price_alert_id': 'pal_1',
      'instrument_id': 'ins_1',
      'status': 'OPEN',
      'title': 'RELIANCE is above 100.00 INR',
      'detail': 'It reached 100.05 INR, a generated price.',
      'occurrences': 1,
      'first_at': '2026-12-23T10:00:00Z',
      'last_at': '2026-12-23T10:00:00Z',
      'acknowledged_at': null,
      'simulated': true,
    };
    server.priceNotices = [notice];
    server.answers['POST /v1/price-notices/pno_1/acknowledge'] = (_) {
      final seen = {...notice, 'status': 'RESOLVED', 'acknowledged_at': '2026-12-23T10:45:00Z'};
      server.priceNotices = [seen];
      return seen;
    };
    await tester.pump(const Duration(seconds: 30));
    await settle(tester);
    // One halt and one price.
    await tap(tester, find.byTooltip(Strings.alertsUnseen(2)));
    expect(find.text('RELIANCE is above 100.00 INR'), findsOneWidget);
    expect(find.text('It reached 100.05 INR, a generated price.'), findsOneWidget);
    await tap(tester, find.text(Strings.markSeen).last);
    expect(server.calls('/acknowledge').single.headers['idempotency-key'], isNotEmpty);
    expect(find.text('RELIANCE is above 100.00 INR'), findsNothing);
    expect(find.text(Strings.noNewPriceReached), findsOneWidget);
    expect(find.text('Trading is halted'), findsOneWidget);
    await tap(tester, find.text(Strings.alertsAll));
    expect(find.text('RELIANCE is above 100.00 INR'), findsOneWidget);
    await tap(tester, find.text(Strings.seePriceAlerts));
    expect(find.text(Strings.priceAlertsIntro), findsOneWidget);
  });

  testWidgets('V3-06.13: a reached loss limit counts on the bell, and seen is not over', (tester) async {
    final server = await open(tester, []);
    Map<String, dynamic> notice(String kind, {String? seen, String? ended}) => {
      'notice_id': 'ano_1',
      'account_id': server.accounts.single['account_id'],
      'kind': kind,
      'status': ended == null ? 'OPEN' : 'RESOLVED',
      'title': 'The daily loss limit was reached',
      'detail': 'In the server’s words.',
      'first_at': '2026-12-23T10:00:00Z',
      'resolved_at': ended,
      'acknowledged_at': seen,
      'simulated': true,
    };
    // A kind this build has never heard of is shown all the same.
    server.accountNotices = [notice('SOMETHING_NEW')];
    server.answers['POST /v1/account-notices/ano_1/acknowledge'] = (_) {
      server.accountNotices = [notice('SOMETHING_NEW', seen: '2026-12-23T10:45:00Z')];
      return server.accountNotices.single;
    };
    await tester.pump(const Duration(seconds: 30));
    await settle(tester);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(1)));
    expect(find.text('The daily loss limit was reached'), findsOneWidget);
    expect(find.text('In the server’s words.'), findsOneWidget);
    expect(find.text(server.accounts.single['name'] as String), findsOneWidget);
    await tap(tester, find.text(Strings.markSeen));
    expect(server.calls('/acknowledge').single.headers['idempotency-key'], isNotEmpty);
    // Still over its limit, so still listed as open.
    expect(find.text('The daily loss limit was reached'), findsOneWidget);
    expect(find.text(Strings.warning), findsOneWidget);
    expect(find.text(Strings.markSeen), findsNothing);
    server.accountNotices = [notice('SOMETHING_NEW', seen: '2026-12-23T10:45:00Z', ended: '2026-12-23T11:00:00Z')];
    await tap(tester, find.text(Strings.alertsAll));
    expect(find.text(Strings.alertOver), findsOneWidget);
    await tap(tester, find.text(Strings.alertsOpen));
    expect(find.text(Strings.noOpenAccountNotices), findsOneWidget);
    // A bot that stopped by itself waits for a person, at the bots and not at the limits.
    server.accountNotices = [notice('BOT_STOPPED', seen: '2026-12-23T10:45:00Z')];
    await tap(tester, find.text(Strings.alertsAll));
    await tap(tester, find.text(Strings.seeBots));
    expect(find.text(Strings.botsIntro), findsOneWidget);
    await tap(tester, find.byType(BackButton));
    await tap(tester, find.byType(BackButton));
    expect(find.byTooltip(Strings.alerts), findsOneWidget);
  });

  testWidgets('V3-02.04: an account short of margin leads to what that account holds', (tester) async {
    final server = await open(tester, []);
    const second = 'acc_01jg2m4t6y8a0c2e4g6j8m0p3s';
    server.accounts = [
      ...server.accounts,
      {...server.accounts.single, 'account_id': second, 'name': 'Contracts'},
    ];
    server.accountNotices = [
      {
        'notice_id': 'ano_2',
        'account_id': second,
        'kind': 'MARGIN_SHORT',
        'status': 'OPEN',
        'title': 'An account no longer covers its margin',
        'detail': 'Nothing is closed for you.',
        'first_at': '2026-12-23T10:00:00Z',
        'resolved_at': null,
        'acknowledged_at': null,
        'simulated': true,
      },
    ];
    await tester.pump(const Duration(seconds: 30));
    await settle(tester);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(1)));
    expect(find.text('Nothing is closed for you.'), findsOneWidget);
    await tap(tester, find.text(Strings.seePositions));
    expect(find.widgetWithText(AppBar, Strings.portfolio), findsOneWidget);
    expect(server.calls('/v1/accounts/$second/positions'), isNotEmpty);
  });

  testWidgets('reached prices that cannot be read do not hide a halt', (tester) async {
    final server = await open(tester, [alertJson('2r')]);
    server.failing = {'/v1/price-notices'};
    await tester.pump(const Duration(seconds: 30));
    await settle(tester);
    await tap(tester, find.byTooltip(Strings.alertsUnknown));
    expect(find.text('Trading is halted'), findsOneWidget);
    expect(find.text(Strings.noNewPriceReached), findsNothing);
  });

  testWidgets('an alert of a kind this build does not know is shown plainly and hides no other', (tester) async {
    await open(tester, [
      alertJson('2r'),
      alertJson('2s', kind: 'SOMETHING_NEW', severity: 'INFO', title: 'A new kind of alert', subject: 'NEW_THING'),
    ]);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(2)));
    expect(find.text('Trading is halted'), findsOneWidget);
    expect(find.text('A new kind of alert'), findsOneWidget);
  });

  testWidgets('without an answer an alert is not shown as seen', (tester) async {
    final server = await open(tester, [alertJson('2r')]);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(1)));
    server.dropOnce.add('POST /v1/alerts/${server.alerts.single['alert_id']}/acknowledge');
    await tap(tester, find.text(Strings.markSeen));
    expect(find.text(Strings.markSeen), findsOneWidget);
    expect(find.textContaining('Seen 2026'), findsNothing);
  });

  testWidgets('an alert leads to its order, or to risk', (tester) async {
    await open(tester, [
      alertJson('2r'),
      alertJson('2s', kind: 'UNKNOWN_ORDER', title: 'The outcome of an order is unknown', subject: 'ORDER'),
    ]);
    await tap(tester, find.byTooltip(Strings.alertsUnseen(2)));
    expect(find.text(Strings.seeTheOrder), findsOneWidget);
    await tap(tester, find.text(Strings.seeRisk));
    expect(find.widgetWithText(AppBar, Strings.risk), findsOneWidget);
  });
}
