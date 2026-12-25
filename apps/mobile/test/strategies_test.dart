// V3-04.04, client side: strategies, their versions and their tests on past prices. A result
// on unseen data is never mixed up with a tuned one, and nothing reads as a promise.
import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:aadhi_mobile/src/widgets/equity_chart.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const strategyId = 'str_01jg2m4t6y8a0c2e4g6j8m0p2r';
const versionId = 'stv_01jg2m4t6y8a0c2e4g6j8m0p2r';
const backtestId = 'bt_01jg2m4t6y8a0c2e4g6j8m0p2r';
const strategyPath = '/v1/strategies/$strategyId';
const backtestPath = '/v1/backtests/$backtestId';

Map<String, dynamic> inr(String amount) => {'amount': amount, 'currency': 'INR'};

Map<String, dynamic> strategyJson({String status = 'DRAFT', String? author, bool saved = true}) => {
  'strategy_id': strategyId,
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'name': 'Slow trend',
  'kind': 'TREND_FOLLOWING',
  'status': status,
  'created_by': author ?? (meJson()['user'] as Map)['user_id'],
  'created_at': '2026-12-22T09:30:00Z',
  'summary': 'Buy on a cross. A walk-forward test may choose between values for: params.indicators.fast.period.',
  'holdout_from': '2026-06-01T00:00:00Z',
  'versions': [
    if (saved)
      {
        'strategy_version_id': versionId,
        'strategy_id': strategyId,
        'version': 2,
        'spec': {'spec_version': 1},
        'spec_hash': 'a' * 64,
        'sdk_version': 'strategy-sdk@1.0.0',
        'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
        'created_at': '2026-12-22T09:31:00Z',
      },
  ],
};

Map<String, dynamic> metrics(String net, String returned) => {
  'net_pnl': inr(net),
  'gross_pnl': inr('500.00'),
  'total_costs': inr('120.50'),
  'return_pct': returned,
  'return_low_pct': '-22.3744',
  'return_high_pct': '95.7800',
  'benchmark_return_pct': '59.6385',
  'cash_return_pct': '0',
  'max_drawdown_pct': '19.1900',
  'trades': 32,
  'profit_factor': '1.4200',
  'capacity_estimate': inr('2500000.00'),
};

Map<String, dynamic> backtestJson({
  String status = 'SUCCEEDED',
  String mode = 'WALK_FORWARD',
  String verdict = 'BASELINE_STRONGER',
  int before = 0,
}) {
  final done = status == 'SUCCEEDED';
  final walk = mode == 'WALK_FORWARD';
  return {
    'backtest_id': backtestId,
    'strategy_id': strategyId,
    'status': status,
    'request': {
      'strategy_version_id': versionId,
      'instrument_ids': [relianceId],
      'from': '2024-01-01T00:00:00Z',
      'to': '2026-01-01T00:00:00Z',
      'initial_capital': inr('100000'),
      'cost_model_version': 'in-equity-delivery-v1',
      'mode': mode,
    },
    if (done) 'in_sample': metrics('29737.00', '29.7370'),
    if (done && walk) 'out_of_sample': metrics('-3389.50', '-3.3895'),
    'attempts_before_this': before,
    'interval': '1d',
    'data_source': 'SYNTHETIC',
    if (done)
      'assessment': {
        'verdict': verdict,
        'reasons': [verdict],
        'plain_reason': 'Buying and holding did at least as well. Not a forecast of profit.',
        'judged_on': walk ? 'OUT_OF_SAMPLE' : 'IN_SAMPLE_ONLY',
        'gate_version': 'research-gate@1',
      },
    if (done && walk)
      'folds': [
        {
          'fold': 1,
          'train_from': '2024-01-01T00:00:00Z',
          'train_to': '2024-07-01T00:00:00Z',
          'test_from': '2024-07-01T00:00:00Z',
          'test_to': '2025-01-01T00:00:00Z',
          'chosen_parameters': {'params.indicators.fast.period': 15},
          'combinations_tried': 3,
          'train': metrics('1.00', '7.1000'),
          'test': metrics('1.00', '-10.0845'),
        },
      ],
    if (status == 'FAILED') 'failure_reason': 'There are too few candles in this period.',
    'fingerprint': 'f' * 64,
    'created_at': '2026-12-22T10:00:00Z',
    'simulated': true,
  };
}

Map<String, dynamic> curveJson({int points = 3}) => {
  'backtest_id': backtestId,
  'currency': 'INR',
  'segment': 'OUT_OF_SAMPLE',
  'points': [
    for (var day = 1; day <= points; day++)
      {'at': '2024-07-0${day}T00:00:00Z', 'equity': '10000$day.10', 'benchmark_equity': day == 2 ? null : '10100$day'},
  ],
  'fills': [
    {
      'at': '2024-07-02T00:00:00Z',
      'instrument_id': relianceId,
      'side': 'BUY',
      'quantity': '82',
      'price': '1204.60',
      'reference_price': '1203.93',
      'costs': '174.12',
      'order_type': 'MARKET',
      'reason': 'entry rule',
    },
  ],
  'fills_truncated': false,
  'simulated': true,
};

void main() {
  Future<FakeServer> start(
    WidgetTester tester, {
    Map<String, dynamic>? strategy,
    List<Map<String, dynamic>>? tests,
    void Function(FakeServer server)? prepare,
  }) async {
    tester.view.physicalSize = const Size(400, 3600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final listed = tests ?? [backtestJson()];
    t.server.answers.addAll({
      '/v1/strategies': (_) => {
        'items': [strategy ?? strategyJson()],
      },
      strategyPath: (_) => strategy ?? strategyJson(),
      '/v1/backtests': (_) => {'items': listed, 'simulated': true},
      '/v1/research/evaluations': (_) => {'items': <Object>[], 'simulated': true},
      backtestPath: (_) => listed.first,
      '$backtestPath/equity-curve': (_) => curveJson(),
    });
    prepare?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.strategies);
    return t.server;
  }

  Future<void> openStrategy(WidgetTester tester) async {
    await tester.tap(find.text('Slow trend'));
    await settle(tester);
  }

  Future<void> openTest(WidgetTester tester) async {
    await openStrategy(tester);
    await tester.tap(find.text('2026-12-22 10:00:00 UTC'));
    await settle(tester);
  }

  testWidgets('no strategies is said plainly, and a longer list is read on request', (tester) async {
    final server = await start(
      tester,
      prepare: (s) => s.answers['/v1/strategies'] = (query) => {
        'items': <Object>[],
        'next_cursor': query['limit'] == '50' ? 'more' : null,
      },
    );
    expect(find.text(Strings.noStrategies), findsOneWidget);
    await tester.tap(find.text(Strings.loadMore));
    await settle(tester);
    expect(server.calls('/v1/strategies').last.url.queryParameters['limit'], '100');
    expect(find.text(Strings.loadMore), findsNothing);
  });

  testWidgets('a strategy shows its rules in words, its version and what is held back', (tester) async {
    final server = await start(tester);
    expect(find.text('Trend following'), findsOneWidget);
    expect(find.text('No evidence yet'), findsOneWidget);
    await openStrategy(tester);
    expect(find.textContaining('may choose between values for: fast period.'), findsOneWidget);
    expect(find.textContaining('Version 2, saved 2026-12-22 09:31:00 UTC'), findsOneWidget);
    expect(find.textContaining('Prices from 2026-06-01 00:00:00 UTC on are held back'), findsOneWidget);
    // Both the list of tests and the Evidence Card ask for this strategy's own.
    expect(
      [for (final call in server.calls('/v1/backtests')) call.url.queryParameters['strategy_id']],
      [strategyId, strategyId],
    );
    // The figure shown is the one on data the rules had not seen, a loss, not the tuned gain.
    expect(find.text('Version 2, walk-forward'), findsOneWidget);
    expect(find.text('After costs: \u22123389.50 INR'), findsOneWidget);
    // On the test in the list, and on the Evidence Card.
    expect(find.text('Buy and hold did as well or better'), findsNWidgets(2));
    expect(find.text(Strings.evidenceFrom(2, check: false)), findsOneWidget);
  });

  testWidgets('a finished test keeps unseen and tuned results apart and says its prices are made up', (tester) async {
    await start(tester, tests: [backtestJson(before: 3)]);
    await openTest(tester);
    expect(tester.takeException(), isNull);
    expect(find.byType(SimulatedBadge), findsWidgets);
    expect(find.text('Buying and holding did at least as well. Not a forecast of profit.'), findsOneWidget);
    expect(find.text(Strings.testedBefore(3)), findsOneWidget);
    double centre(String text) => tester.getCenter(find.text(text)).dx;
    expect(centre('\u22123389.50 INR'), closeTo(centre(Strings.onUnseen), 40));
    expect(centre('+29737.00 INR'), closeTo(centre(Strings.onTuned), 40));
    expect(find.text('\u22123.3895%'), findsOneWidget);
    expect(find.text('\u221222.3744% to 95.78%'), findsNWidgets(2));
    // Doubled costs, winning trades and six of the newer measures were not given, in either column.
    expect(find.text(Strings.unknownAmount), findsNWidgets(16));
    expect(find.text('fast period 15'), findsOneWidget);
    expect(find.text(Strings.syntheticWarning), findsOneWidget);
    expect(find.text('Version 2'), findsOneWidget);
    expect(find.text(Strings.unseenParts), findsOneWidget);
  });

  testWidgets('the chart reads out the exact amounts sent, also where the baseline has a gap', (tester) async {
    await start(tester);
    await openTest(tester);
    expect(find.text('${Strings.thisStrategy} 100003.10 INR'), findsOneWidget);
    expect(find.text('${Strings.buyAndHold} 101003 INR'), findsOneWidget);
    final chart = find.descendant(of: find.byType(EquityChart), matching: find.byType(GestureDetector));
    await tester.tapAt(tester.getCenter(chart));
    await tester.pump();
    expect(find.text('${Strings.thisStrategy} 100002.10 INR'), findsOneWidget);
    expect(find.text('${Strings.buyAndHold} ${Strings.unknownAmount}'), findsOneWidget);
    expect(find.bySemanticsLabel(Strings.chartLabel('2024-07-01', '2024-07-03', '100003.10 INR')), findsOneWidget);
    await tester.tap(find.text(Strings.simulatedTrades(1, cut: false)));
    await settle(tester);
    expect(find.text('Buy RELIANCE, 82 at 1204.60 INR'), findsOneWidget);
    expect(find.textContaining('Costs 174.12 INR'), findsOneWidget);
  });

  testWidgets('V3-14.03: a line about prices not for sharing stands with the list, the test and its trades', (
    tester,
  ) async {
    const line = 'Worked out from CoinDCX prices. Not for sharing.';
    await start(
      tester,
      tests: [
        {...backtestJson(), 'sharing_notice': line},
      ],
      prepare: (s) => s.answers
        ..['$backtestPath/equity-curve'] = ((_) => {...curveJson(), 'sharing_notice': line})
        ..['$backtestPath/trades'] = (_) => {
          'backtest_id': backtestId,
          'strategy_version_id': versionId,
          'currency': 'INR',
          'trades': <Object>[],
          'sharing_notice': line,
          'simulated': true,
        },
    );
    await openStrategy(tester);
    // With the evidence of the version and with the list of its tests.
    expect(find.text(line), findsNWidgets(2));
    await tester.tap(find.text('2026-12-22 10:00:00 UTC'));
    await settle(tester);
    await tester.tap(find.text(Strings.showTrades));
    await settle(tester);
    expect(find.text(line), findsNWidgets(3));
  });

  testWidgets('a single run has one column and too short a curve is not drawn', (tester) async {
    await start(
      tester,
      tests: [backtestJson(mode: 'SINGLE', verdict: 'NOT_ENOUGH_EVIDENCE')],
      prepare: (s) => s.answers['$backtestPath/equity-curve'] = (_) => curveJson(points: 1),
    );
    await openTest(tester);
    expect(find.text(Strings.wholePeriod), findsOneWidget);
    expect(find.text(Strings.onUnseen), findsNothing);
    expect(find.text(Strings.tooLittleData), findsOneWidget);
    expect(find.byType(EquityChart), findsNothing);
  });

  testWidgets('a running test is read again until it ends, and then its result appears', (tester) async {
    var test = backtestJson(status: 'QUEUED');
    final server = await start(tester, prepare: (s) => s.answers[backtestPath] = (_) => test);
    await openTest(tester);
    expect(find.text(Strings.testWaiting), findsOneWidget);
    expect(server.calls('/equity-curve'), isEmpty);
    test = backtestJson();
    await tester.pump(const Duration(seconds: 3));
    await settle(tester);
    expect(find.text(Strings.results), findsOneWidget);
    final reads = server.calls(backtestPath).length;
    await tester.pump(const Duration(seconds: 10));
    await settle(tester);
    expect(server.calls(backtestPath).length, reads);
    expect(server.calls('/equity-curve').length, 1);
  });

  testWidgets('V3-08.08: completed trades are read when asked for, with the return before and after costs', (
    tester,
  ) async {
    final server = await start(
      tester,
      prepare: (s) => s.answers['$backtestPath/trades'] = (_) => {
        'backtest_id': backtestId,
        'strategy_version_id': versionId,
        'currency': 'INR',
        'trades': [
          for (final (net, gross, sample) in [('0.0125', '0.0150', 'OUT'), ('-0.020412345', '-0.0179', 'IN')])
            {
              'instrument_id': relianceId,
              'side': 'BUY',
              'entry_time': '2024-07-02T00:00:00Z',
              'exit_time': '2024-07-09T00:00:00Z',
              'entry_price': '1204.60',
              'exit_price': '1222.10',
              'quantity': '82',
              'net_return': net,
              'gross_return': gross,
              'fold': 1,
              'sample': sample,
            },
        ],
        'trades_truncated': true,
        'simulated': true,
      },
    );
    await openTest(tester);
    expect(server.calls('/trades'), isEmpty);
    expect(find.text('2500000.00 INR'), findsWidgets);
    expect(find.text(Strings.capacityNote), findsOneWidget);
    await tester.tap(find.text(Strings.showTrades));
    await settle(tester);
    expect(find.text('RELIANCE: +1.25% after costs, +1.5% before'), findsOneWidget);
    expect(find.text('RELIANCE: \u22122.0412% after costs, \u22121.79% before'), findsOneWidget);
    expect(find.textContaining('On unseen data, step 1'), findsOneWidget);
    expect(find.text(Strings.tradesCut), findsOneWidget);
  });

  testWidgets('a test that failed says why and shows no figures', (tester) async {
    await start(tester, tests: [backtestJson(status: 'FAILED')]);
    await openTest(tester);
    expect(find.text('There are too few candles in this period.'), findsOneWidget);
    expect(find.text(Strings.results), findsNothing);
  });

  testWidgets('the author suspends a strategy, and a repeat after no answer is the same request', (tester) async {
    var current = strategyJson();
    final server = await start(
      tester,
      prepare: (s) {
        s.answers[strategyPath] = (_) => current;
        s.answers['$strategyPath/suspend'] = (_) => current = strategyJson(status: 'SUSPENDED');
        s.dropOnce.add('POST $strategyPath/suspend');
      },
    );
    await openStrategy(tester);
    await tester.tap(find.text(Strings.suspend));
    await settle(tester);
    expect(find.text(Strings.suspendDetail('Slow trend')), findsOneWidget);
    expect(server.calls('/suspend'), isEmpty);
    await tester.tap(find.text(Strings.suspendStrategy));
    await settle(tester);
    expect(find.text(Strings.failureTitle(const ApiFailure(kind: ApiFailureKind.offline))), findsOneWidget);
    await tester.tap(find.text(Strings.suspendStrategy));
    await settle(tester);
    final sent = server.calls('/suspend');
    expect(sent, hasLength(2));
    expect(sent.map((r) => r.headers['Idempotency-Key']).toSet(), hasLength(1));
    expect(find.text('Suspended'), findsOneWidget);
    expect(find.text(Strings.suspend), findsNothing);
  });

  testWidgets('someone who is neither the author nor in charge of risk is not offered to suspend', (tester) async {
    await start(
      tester,
      strategy: strategyJson(author: 'usr_01jg2m4t6y8a0c2e4g6j8m0p9z'),
      prepare: (s) => (s.me['membership'] as Map)['roles'] = ['RETAIL_TRADER'],
    );
    await openStrategy(tester);
    expect(find.text(Strings.theRules), findsOneWidget);
    expect(find.text(Strings.suspend), findsNothing);
  });

  testWidgets('a strategy without a saved version or a test says so', (tester) async {
    await start(tester, strategy: strategyJson(saved: false), tests: []);
    await openStrategy(tester);
    expect(find.text(Strings.noVersion), findsOneWidget);
    expect(find.text(Strings.notTested), findsOneWidget);
  });
}
