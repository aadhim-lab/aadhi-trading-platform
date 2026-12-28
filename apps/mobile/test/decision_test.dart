// V3-13.19 (decision timeline), client side: the phone shows what the signed events say, in
// their order, and never guesses at one it does not understand.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();

  late FakeSharer sharer;

  Future<FakeServer> open(WidgetTester tester, void Function(FakeServer) arrange) async {
    sharer = FakeSharer();
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.orders = [
      orderJson(state: 'RISK_REJECTED', reasons: ['RISK_LIMIT']),
    ];
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: FakePicker(), sharer: sharer));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.trade);
    await tester.tap(find.text('Buy 10 RELIANCE'));
    await settle(tester);
    await tester.tap(find.text(Strings.openDecision));
    await settle(tester);
    return t.server;
  }

  testWidgets('V3-13.19: a refused order shows every signed step and the check that failed', (tester) async {
    await open(
      tester,
      (s) => s.timeline = timelineJson([
        ('CANDIDATE_ADMITTED', {'side': 'BUY', 'quantity': '10', 'signal_id': null}),
        ('PROPOSED', {'intent_id': 'int_1'}),
        (
          'RISK_DECIDED',
          {
            'outcome': 'REJECTED',
            'checks': [
              {'check': 'max_daily_loss', 'passed': true, 'limit': null},
              {'check': 'max_order_notional', 'passed': false, 'limit': '20000', 'observed': null},
            ],
          },
        ),
        (
          'DECISION_MADE',
          {
            'decision_code': 'REJECTED',
            'reason_codes': ['RISK_LIMIT'],
          },
        ),
        ('ORDER_STATE', {'state': 'RISK_REJECTED'}),
      ]),
    );
    expect(find.byType(SimulatedBadge), findsOneWidget);
    expect(find.text(Strings.aPersonByHand), findsOneWidget);
    expect(find.text('RELIANCE · NSE'), findsOneWidget);
    expect(find.text('Buy 10'), findsOneWidget);
    expect(find.text(Strings.checksOf(1, 2)), findsOneWidget);
    expect(find.text(Strings.checkAgainstLimit('20000', Strings.notKnown)), findsOneWidget);
    expect(find.text('Rejected: ${Strings.reasonCodeText('RISK_LIMIT')}'), findsOneWidget);
    expect(find.text('Rejected by risk'), findsOneWidget);
    expect(find.text(Strings.signedAs('12345678…abcdef')), findsNWidgets(5));
    expect(find.text(Strings.moreMayFollow), findsNothing);
    double top(String text) => tester.getTopLeft(find.text(text)).dy;
    expect(top('Request received'), lessThan(top('Risk check done')));
    expect(top('Risk check done'), lessThan(top('Decision made')));
  });

  testWidgets('the reason written by the server is shown as it is', (tester) async {
    await open(tester, (s) => s.passport = passportJson(plainReason: 'The order is above your limit.'));
    expect(find.text('The order is above your limit.'), findsOneWidget);
  });

  testWidgets('codes newer than the app are shown as sent, and facts it cannot read are left out', (tester) async {
    await open(
      tester,
      (s) => s.timeline = timelineJson([
        ('CANDIDATE_ADMITTED', {'side': 'BUY', 'quantity': 10}),
        ('RISK_DECIDED', {'outcome': null, 'checks': 'none'}),
        (
          'DECISION_MADE',
          {
            'decision_code': 'ON_HOLD',
            'reason_codes': ['NEW_REASON', 7],
          },
        ),
        ('ORDER_STATE', <String, Object?>{}),
      ], complete: false),
    );
    expect(tester.takeException(), isNull);
    expect(find.text('Buy 10'), findsNothing);
    expect(find.text('On hold: New reason'), findsOneWidget);
    expect(find.text(Strings.moreMayFollow), findsOneWidget);
  });

  testWidgets('one part failing does not hide the other', (tester) async {
    await open(tester, (s) => s.failing = {'/v1/decisions/$decisionId/timeline'});
    expect(find.text(Strings.aPersonByHand), findsOneWidget);
    expect(find.text('The server had a problem'), findsOneWidget);
  });

  Map<String, dynamic> job(
    String status, {
    String? then,
    String? now,
    List<String> differences = const [],
    String? detail,
  }) => {
    'replay_id': 'rpy_1',
    'decision_id': decisionId,
    'replay_type': 'EVIDENCE',
    'status': status,
    'input_manifest_hash': 'a' * 64,
    'original_decision_code': then,
    'replayed_decision_code': now,
    'outcome_kind': 'VERIFICATION',
    'differences': differences,
    'detail': detail,
    'created_at': '2026-12-23T10:00:00Z',
    'finished_at': status == 'RUNNING' ? null : '2026-12-23T10:00:02Z',
    'simulated': true,
  };

  Future<void> check(WidgetTester tester) async {
    await tester.ensureVisible(find.text(Strings.checkDecision));
    await tester.pump();
    await tester.tap(find.text(Strings.checkDecision));
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await tester.pump();
  }

  testWidgets('V3-14.05: the line about figures not for sharing is with the record, its events and a check', (
    tester,
  ) async {
    const line = 'Contains figures derived from CoinDCX prices. Not for sharing.';
    await open(tester, (s) {
      s.passport = {...s.passport, 'sharing_notice': line};
      s.timeline = {...s.timeline, 'sharing_notice': line};
      s.answers['/v1/replays'] = (_) => {...job('MATCHED'), 'sharing_notice': line};
    });
    expect(find.text(line), findsNWidgets(2));
    await check(tester);
    await settle(tester);
    expect(find.text(line), findsNWidgets(3));
  });

  testWidgets('V3-13.15: checking a decision again waits for the answer and says it came out the same', (tester) async {
    var answer = job('RUNNING');
    final server = await open(tester, (s) {
      s.answers['/v1/replays'] = (_) => answer;
      s.answers['/v1/replays/rpy_1'] = (_) => answer;
    });
    expect(server.calls('/v1/replays'), isEmpty);
    await check(tester);
    expect(find.text(Strings.checking), findsOneWidget);
    answer = job('MATCHED', then: 'REJECTED', now: 'REJECTED', detail: 'Every value matched.');
    await tester.pump(const Duration(seconds: 2));
    await settle(tester);
    expect(find.text('It came out the same'), findsOneWidget);
    expect(find.text('Every value matched.'), findsOneWidget);
    final sent = jsonDecode(server.calls('/v1/replays').single.body) as Map<String, dynamic>;
    expect(sent['decision_id'], decisionId);
    expect(sent['replay_type'], 'EVIDENCE');
    final reads = server.calls('/v1/replays/rpy_1').length;
    await tester.pump(const Duration(seconds: 6));
    expect(server.calls('/v1/replays/rpy_1').length, reads);
  });

  testWidgets('V3-13.15: a different outcome names both decisions and what differs', (tester) async {
    await open(
      tester,
      (s) =>
          s.answers['/v1/replays'] = (_) =>
              job('MISMATCHED', then: 'REJECTED', now: 'APPROVED', differences: ['decision_code', 'total_cost']),
    );
    await check(tester);
    await settle(tester);
    expect(find.text('It came out differently'), findsOneWidget);
    expect(find.text('Decision code\nTotal cost'), findsOneWidget);
    expect(find.text(Strings.originalDecision), findsOneWidget);
    expect(find.text(Strings.replayedDecision), findsOneWidget);
  });

  testWidgets('V3-13.15: a decision that cannot be checked is not shown as matching', (tester) async {
    await open(
      tester,
      (s) =>
          s.answers['/v1/replays'] = (_) =>
              job('UNVERIFIABLE', then: 'RECEIVED', detail: 'The record does not hold the inputs to re-run it: side.'),
    );
    await check(tester);
    await settle(tester);
    expect(find.text('It cannot be checked'), findsOneWidget);
    expect(find.textContaining('does not hold the inputs'), findsOneWidget);
    expect(find.text('It came out the same'), findsNothing);
  });

  group('V3-27.12: what another choice would have decided', () {
    Map<String, String> inr(String amount) => {'amount': amount, 'currency': 'INR'};
    Map<String, dynamic> whatIf({bool available = true}) {
      const common = {'available': true, 'absence_reason': null, 'simulated': true};
      return {
        ...job('MATCHED', then: 'PROPOSED', now: 'NO_TRADE'),
        'replay_type': 'COUNTERFACTUAL',
        'outcome_kind': 'HYPOTHETICAL',
        if (!available) ...{'status': 'UNVERIFIABLE', 'detail': 'The record lacks what the estimate needs: quote.'},
        'results': {
          'expected': {
            ...common,
            'kind': 'EXPECTED',
            'label': 'Expected when decided: a forecast, not a result',
            'decision_code': 'PROPOSED',
            'gross_edge': inr('3000.00'),
            'net_edge': inr('2650.00'),
            'conservative_net_edge': inr('900.00'),
            'statement': 'As recorded.',
          },
          'actual': {
            ...common,
            'kind': 'ACTUAL',
            'label': 'Actual, as recorded',
            'order_refs': <String>[],
            'order_state': null,
            'fill_refs': <String>[],
            'reconciliation_status': null,
            'outcome_ref': null,
            'statement': 'No order is recorded.',
          },
          'hypothetical': {
            ...common,
            'available': available,
            'kind': 'HYPOTHETICAL',
            'label': 'Hypothetical: an alternative, not a result',
            'basis': 'COUNTERFACTUAL',
            'decision_code': 'NO_TRADE',
            'gross_edge': inr('60000.00'),
            'net_edge': inr('41000.00'),
            'conservative_net_edge': inr('-1200.00'),
            'statement': 'It did not happen and nothing was traded on it.',
          },
        },
        'counterfactual': {
          'alternative': {'kind': 'CHANGED_INPUTS', 'quantity': '2000'},
          'alternative_artifact_hash': 'e' * 64,
          'changed': ['quantity'],
          'decision_changed': true,
          'reason_codes': ['RISK_LIMIT'],
          'as_of': '2026-12-23T10:00:00Z',
          'policy_version': 'voro-policy@1',
          'fee_schedule_version': 'paper-assumed@1',
          'benchmark_ref': null,
          'estimated_cost': inr('19000.00'),
          'fill_estimate': {
            'model': 'recorded-touch@1',
            'state': 'FULL',
            'requested_quantity': '2000',
            'fillable_quantity': '2000',
            'share_of_shown_size': '0.4',
            'statement': '5000 was shown at the best price at that moment.',
          },
          'net_edge_low': inr('-29000.00'),
          'net_edge_high': inr('81000.00'),
          'limits': ['It does not say what the market did afterwards.'],
          'label': 'Hypothetical: an alternative, not a result',
          'simulated': true,
        },
      };
    }

    Future<void> ask(WidgetTester tester) async {
      await tester.ensureVisible(find.text(Strings.workItOut));
      await tester.pump();
      await tester.tap(find.text(Strings.workItOut));
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
      await settle(tester);
    }

    testWidgets('the recorded and the hypothetical figures stand apart, with what is left out', (tester) async {
      final server = await open(tester, (s) => s.answers['/v1/replays'] = (_) => whatIf());
      await tester.ensureVisible(find.text(Strings.doNothing));
      await tester.tap(find.text(Strings.doNothing));
      await settle(tester);
      await tester.tap(find.text(Strings.anotherQuantity).last);
      await settle(tester);
      await ask(tester);
      expect(find.text(Strings.quantityAboveZero), findsOneWidget);
      expect(server.calls('/v1/replays'), isEmpty);

      await tester.enterText(find.widgetWithText(TextField, Strings.quantityLabel), '2,000');
      await ask(tester);
      final sent = jsonDecode(server.calls('/v1/replays').single.body) as Map<String, dynamic>;
      expect(sent['replay_type'], 'COUNTERFACTUAL');
      expect((sent['alternative'] as Map<String, dynamic>)['quantity'], '2000');
      expect(find.text(Strings.wouldDecideOtherwise), findsOneWidget);
      double top(String text) => tester.getTopLeft(find.text(text)).dy;
      expect(top(Strings.recordedThen), lessThan(top('+2650.00 INR')));
      expect(top('+2650.00 INR'), lessThan(top(Strings.hypothetical)));
      expect(top(Strings.hypothetical), lessThan(top('+41000.00 INR')));
      expect(find.textContaining('Hypothetical: an alternative, not a result.'), findsOneWidget);
      expect(find.text('It does not say what the market did afterwards.'), findsOneWidget);
    });

    testWidgets('no figure is given when it cannot be worked out', (tester) async {
      await open(tester, (s) => s.answers['/v1/replays'] = (_) => whatIf(available: false));
      await ask(tester);
      expect(find.text(Strings.whatIfNotWorkedOut), findsOneWidget);
      expect(find.text('The record lacks what the estimate needs: quote.'), findsOneWidget);
      expect(find.text(Strings.hypothetical), findsNothing);
    });
  });

  group('AT-31.03, V3-28.08: a signed copy', () {
    Map<String, dynamic> copy(String status) => {
      'export_id': 'exp_1',
      'decision_id': decisionId,
      'status': status,
      'download_urls': {
        if (status == 'READY')
          for (final format in ['JSON_MANIFEST', 'CSV']) format: '/v1/exports/exp_1/files/$format',
      },
      'created_at': '2026-12-23T10:00:00Z',
    };
    // Times to the microsecond, a null and an unusual key order: what is signed is this exact text.
    final manifest = {
      'signature': 'c2ln',
      'manifest_version': 1,
      'events': [
        {'event_time': '2026-12-23T10:00:00.123450Z', 'previous_hash': null, 'sequence': 0},
      ],
      'exported_at': '2026-12-23T10:00:00.000001Z',
    };

    Future<FakeServer> make(
      WidgetTester tester, {
      String status = 'READY',
      String verdict = 'VALID',
      void Function(FakeServer)? arrange,
    }) async {
      final server = await open(tester, (s) {
        s.answers['/v1/decisions/$decisionId/exports'] = (_) => copy(status);
        s.answers['/v1/exports/exp_1'] = (_) => copy(status);
        s.answers['/v1/exports/exp_1/files/JSON_MANIFEST'] = (_) => manifest;
        s.answers['/v1/passport/verify'] = (_) => {'valid': verdict == 'VALID', 'status': verdict, 'checked_events': 5};
        arrange?.call(s);
      });
      await tester.tap(find.text(Strings.makeCopy));
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
      await tester.pump();
      return server;
    }

    Future<void> tap(WidgetTester tester, String text) async {
      await tester.tap(find.text(text));
      await settle(tester);
    }

    testWidgets('V3-14.05: says before it is handed on that its figures are not for sharing', (tester) async {
      const line = 'Contains figures derived from CoinDCX prices. Not for sharing.';
      await make(
        tester,
        arrange: (s) {
          s.answers['/v1/decisions/$decisionId/exports'] = (_) => {...copy('READY'), 'sharing_notice': line};
          s.answers['/v1/exports/exp_1'] = (_) => {...copy('READY'), 'sharing_notice': line};
        },
      );
      expect(find.text(line), findsOneWidget);
    });

    testWidgets('is made, checked as it was received, and handed on byte for byte', (tester) async {
      final server = await make(tester);
      final asked = server.calls('/v1/decisions/$decisionId/exports').single;
      expect(jsonDecode(asked.body), {
        'formats': ['JSON_MANIFEST', 'PDF', 'CSV'],
      });
      expect(asked.headers['Idempotency-Key'], isNotEmpty);
      // Only what the server offers: this record may not be had as a PDF.
      expect(find.text('PDF'), findsNothing);
      expect(find.text('CSV'), findsOneWidget);
      await tap(tester, Strings.checkSignatures);
      expect(server.calls('/v1/passport/verify').single.body, jsonEncode(manifest));
      expect(find.text('Every signature is valid and nothing is missing. 5 events checked.'), findsOneWidget);
      await tap(tester, 'Signed record (JSON)');
      expect(sharer.shared.single.bytes, utf8.encode(jsonEncode(manifest)));
      expect(sharer.shared.single.name, '$decisionId.json');
      expect(sharer.shared.single.type, 'application/json');
    });

    testWidgets('that was altered is never called valid', (tester) async {
      await make(tester, verdict: 'TAMPERED');
      await tap(tester, Strings.checkSignatures);
      expect(find.text('An event was altered after it was signed. 5 events checked.'), findsOneWidget);
      expect(find.byIcon(Icons.verified_user_outlined), findsNothing);
    });

    testWidgets('that could not be checked says so', (tester) async {
      await make(tester, arrange: (s) => s.failing = {'/v1/passport/verify'});
      await tap(tester, Strings.checkSignatures);
      expect(find.text('The server had a problem'), findsOneWidget);
      expect(find.byIcon(Icons.verified_user_outlined), findsNothing);
    });

    testWidgets('is waited for until it is ready', (tester) async {
      final server = await make(tester, status: 'QUEUED');
      expect(find.text(Strings.checkSignatures), findsNothing);
      expect(tester.widget<OutlinedButton>(find.widgetWithText(OutlinedButton, Strings.makeCopy)).onPressed, isNull);
      server.answers['/v1/exports/exp_1'] = (_) => copy('READY');
      await tester.pump(const Duration(seconds: 2));
      await settle(tester);
      expect(find.text(Strings.checkSignatures), findsOneWidget);
    });

    testWidgets('that has expired meanwhile can be made again', (tester) async {
      final server = await make(tester);
      server.failing = {'/v1/exports/exp_1/files/JSON_MANIFEST'};
      server.answers['/v1/exports/exp_1'] = (_) => copy('EXPIRED');
      await tap(tester, Strings.checkSignatures);
      expect(find.text(Strings.copyExpired), findsOneWidget);
      await tap(tester, Strings.makeCopy);
      final keys = {for (final r in server.calls('/v1/decisions/$decisionId/exports')) r.headers['Idempotency-Key']};
      expect(keys, hasLength(2));
      expect(find.text(Strings.checkSignatures), findsOneWidget);
    });

    testWidgets('the phone could not hand on is said', (tester) async {
      await make(tester);
      sharer.broken = true;
      await tap(tester, 'Signed record (JSON)');
      expect(find.text(Strings.fileNotShared), findsOneWidget);
    });
  });
}
