// V3-04.15, client side: the Evidence Card shows one result for one version, the newest and not
// the best looking, with what it was tested on, against what, at which risk and what it leaves open.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/brand/app_theme.dart';
import 'package:aadhi_mobile/src/screens/evidence_card.dart';
import 'package:aadhi_mobile/src/strategies/evidence.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'strategies_test.dart' show backtestJson, inr, metrics, strategyId, versionId;
import 'support/fakes.dart';

const olderVersionId = 'stv_01jg2m4t6y8a0c2e4g6j8m0p1a';

api.StrategyVersion version(int number, {Map<String, Object> risk = const {}}) => api.StrategyVersion.fromJson({
  'strategy_version_id': number == 2 ? versionId : olderVersionId,
  'strategy_id': strategyId,
  'version': number,
  'spec': {'risk': risk},
  'spec_hash': 'b' * 64,
  'sdk_version': 'strategy-sdk@1.0.0',
  'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'created_at': '2026-12-22T09:31:00Z',
})!;

Map<String, dynamic> testJson({String id = 'a', bool unseen = true, String returned = '-3.3895', int before = 0}) => {
  ...backtestJson(mode: unseen ? 'WALK_FORWARD' : 'SINGLE', before: before),
  'backtest_id': 'bt_01jg2m4t6y8a0c2e4g6j8m0p2$id',
  'dataset_hash': 'e' * 64,
  'engine_version': 'backtest@3',
  if (unseen) 'out_of_sample': {...metrics('-3389.50', returned), 'stressed_net_pnl': inr('-2700.00')},
};

Map<String, dynamic> checkJson({bool figures = true, String version = versionId}) => {
  'evaluation_id': 'evl_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'protocol': {
    'strategy_version_id': version,
    'baseline': 'CASH',
    'primary_metric': 'NET_RETURN',
    'holdout_from': '2026-01-01T00:00:00Z',
    'holdout_to': '2026-06-01T00:00:00Z',
    'min_days': 90,
  },
  'protocol_hash': 'd' * 64,
  'status': 'FAILED',
  'earlier_evaluations': 1,
  'plain_reason': 'It did not beat keeping cash.',
  if (figures) 'metrics': metrics('-300.00', '-3.0000'),
  'simulated': true,
};

void main() {
  group('the result that speaks for a version', () {
    Evidence? of(List<Map<String, dynamic>> tests, [List<Map<String, dynamic>> checks = const []]) => Evidence.of(
      versionId,
      [for (final c in checks) api.ExperimentResult.fromJson(c)!],
      [for (final t in tests) api.Backtest.fromJson(t)!],
    );
    final worse = testJson(id: 'a');
    final better = testJson(id: 'b', returned: '40.0000');
    final tuned = testJson(id: 'c', unseen: false);

    test('is the newest, not the best', () {
      expect(of([worse, better])!.metrics.returnPct, '-3.3895');
    });
    test('is one on unseen prices before one on tuned prices, even when that is older', () {
      expect(of([tuned, better])!.test!.backtestId, better['backtest_id']);
      expect(of([tuned])!.unseen, isFalse);
    });
    test('is a final check before any test, when it has figures', () {
      expect(of([better], [checkJson()])!.metrics.returnPct, '-3.0000');
      expect(of([better], [checkJson(figures: false)])!.isCheck, isFalse);
    });
    test('is never a failed test or the result of another version', () {
      expect(
        of([
          {...backtestJson(status: 'FAILED')},
        ]),
        isNull,
      );
      expect(of([], [checkJson(version: olderVersionId)]), isNull);
      expect(Evidence.of(olderVersionId, [], [api.Backtest.fromJson(better)!]), isNull);
    });
  });

  Future<FakeServer> show(
    WidgetTester tester, {
    List<Map<String, dynamic>> tests = const [],
    List<Map<String, dynamic>> checks = const [],
    List<api.StrategyVersion>? versions,
    void Function(FakeServer server)? prepare,
  }) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.answers.addAll({
      '/v1/backtests': (_) => {'items': tests, 'simulated': true},
      '/v1/research/evaluations': (_) => {'items': checks, 'simulated': true},
    });
    prepare?.call(t.server);
    await tester.runAsync(t.session.restore);
    await tester.pumpWidget(
      BrandScope(
        brand: loadBrand(),
        child: MaterialApp(
          theme: buildTheme(loadBrand(), Brightness.light),
          home: Scaffold(
            body: SingleChildScrollView(
              child: EvidenceCard(
                session: t.session,
                strategyId: strategyId,
                versions:
                    versions ??
                    [
                      version(2, risk: {'stop_loss_pct': '5.0'}),
                    ],
              ),
            ),
          ),
        ),
      ),
    );
    await settle(tester);
    return t.server;
  }

  Finder row(String label, String value) => find.ancestor(
    of: find.text(label),
    matching: find.ancestor(of: find.text(value), matching: find.byType(Row)),
  );

  testWidgets('shows the test data, the comparison, the risk and the limits', (tester) async {
    await show(tester, tests: [testJson(before: 3)]);
    expect(tester.takeException(), isNull);
    expect(find.byType(SimulatedBadge), findsOneWidget);
    for (final part in [Strings.testData, Strings.againstSimpler, Strings.risk, Strings.limits]) {
      expect(find.text(part), findsOneWidget);
    }
    expect(row(Strings.instrument, 'RELIANCE'), findsOneWidget);
    expect(row(Strings.dataVersion, 'eeeeeeeeee…eeeeee'), findsOneWidget);
    expect(find.byTooltip('e' * 64), findsOneWidget);
    expect(row(Strings.testEngine, 'backtest@3'), findsOneWidget);
    expect(row(Strings.seenWhileTuning, Strings.no), findsOneWidget);
    // The figure on unseen prices, not the better one it was tuned on.
    expect(row(Strings.strategyAfterCosts, '\u22123.3895%'), findsOneWidget);
    expect(find.text('29.737%'), findsNothing);
    expect(row(Strings.buyingAndHolding, '59.6385%'), findsOneWidget);
    expect(row(Strings.largestFall, '19.19%'), findsOneWidget);
    expect(row(Strings.doubledCosts, '\u22122700.00 INR'), findsOneWidget);
    expect(row(Strings.yearlySwings, Strings.unknownAmount), findsOneWidget);
    expect(row(Strings.sellsAfterFall, '5%'), findsOneWidget);
    expect(find.text(Strings.noStopLoss), findsNothing);
    expect(find.text(Strings.triedBefore(3, check: false)), findsOneWidget);
    expect(find.text('Buy and hold did as well or better'), findsOneWidget);
    expect(find.text(Strings.syntheticWarning), findsOneWidget);
    expect(find.text(Strings.pastIsPast), findsOneWidget);
    // The name of the cost model could not be read, so its version stands in.
    expect(row(Strings.costsAssumed, 'in-equity-delivery-v1'), findsOneWidget);
  });

  testWidgets('V3-02.04: purchases the money did not pay for are said to be missing', (tester) async {
    Map<String, dynamic> unpaid(int? count, {int? tuned}) {
      final test = testJson();
      return {
        ...test,
        'out_of_sample': {...test['out_of_sample'] as Map<String, dynamic>, 'unpaid_purchases': count},
        'in_sample': {...test['in_sample'] as Map<String, dynamic>, 'unpaid_purchases': tuned},
      };
    }

    await show(
      tester,
      tests: [unpaid(3)],
      prepare: (s) => s.answers['/v1/backtests/${testJson()['backtest_id']}'] = (_) => unpaid(3, tuned: 12),
    );
    expect(find.text(Strings.unpaidPurchases(3)), findsOneWidget);
    await tester.ensureVisible(find.text(Strings.seeAllResults));
    await tester.tap(find.text(Strings.seeAllResults));
    await settle(tester);
    await tester.pumpAndSettle();
    expect(find.byType(EvidenceCard), findsNothing, reason: 'the page with all results is open');
    expect(find.text('${Strings.onUnseen}: ${Strings.unpaidPurchases(3)}'), findsOneWidget);
    expect(find.text('${Strings.onTuned}: ${Strings.unpaidPurchases(12)}'), findsOneWidget);
    await tester.pumpWidget(const SizedBox.shrink());
    await show(tester, tests: [unpaid(null)]);
    expect(find.textContaining('did not pay for one lot'), findsNothing);
  });

  testWidgets('a final check says what it had to beat and how it ended', (tester) async {
    await show(
      tester,
      tests: [testJson(returned: '40.0000')],
      checks: [checkJson()],
    );
    expect(find.text('Did not pass'), findsOneWidget);
    expect(row(Strings.hadToBeat, Strings.keepingCash), findsOneWidget);
    expect(row(Strings.period, '2026-01-01 to 2026-06-01'), findsOneWidget);
    expect(find.text(Strings.triedBefore(1, check: true)), findsOneWidget);
    expect(find.text('40%'), findsNothing);
  });

  testWidgets('V3-14.03: a final check on prices not for sharing says so', (tester) async {
    const line = 'Worked out from CoinDCX prices. Not for sharing.';
    await show(
      tester,
      checks: [
        {...checkJson(), 'sharing_notice': line},
      ],
    );
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('a version without a result borrows none, and a missing stop loss is said', (tester) async {
    await show(tester, tests: [testJson()], versions: [version(1), version(2)]);
    expect(find.text('\u22123.3895%'), findsOneWidget);
    await tester.tap(find.text('Version 2'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Version 1').last);
    await tester.pumpAndSettle();
    expect(find.text(Strings.noEvidence(1)), findsOneWidget);
    expect(find.text(Strings.otherVersionsDoNotCount), findsOneWidget);
    expect(find.text(Strings.noStopLoss), findsOneWidget);
    expect(find.text('\u22123.3895%'), findsNothing);
    expect(find.text(Strings.lookFurtherBack), findsNothing);
  });

  testWidgets('older results are looked for on request', (tester) async {
    await show(
      tester,
      prepare: (s) => s.answers['/v1/backtests'] = (query) => query['cursor'] == null
          ? {'items': <Object>[], 'next_cursor': 'older', 'simulated': true}
          : {
              'items': [testJson()],
              'simulated': true,
            },
    );
    expect(find.text(Strings.noRecentEvidence(2)), findsOneWidget);
    await tester.tap(find.text(Strings.lookFurtherBack));
    await settle(tester);
    expect(row(Strings.strategyAfterCosts, '\u22123.3895%'), findsOneWidget);
  });

  testWidgets('without the final checks no result is passed off as the strongest', (tester) async {
    await show(tester, tests: [testJson()], prepare: (s) => s.answers.remove('/v1/research/evaluations'));
    expect(find.text('\u22123.3895%'), findsNothing);
    expect(find.text(Strings.retry), findsOneWidget);
  });
}
