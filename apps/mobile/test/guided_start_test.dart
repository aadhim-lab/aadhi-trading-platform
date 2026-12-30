// V3-08.10 and V3-25.01, client side: a guided start shows what the server decided and every
// strategy it tried, and starts a bot only after one confirmation, with the server's limits.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'bots_test.dart' show botJson, botPath;
import 'strategies_test.dart' show inr, strategyId, strategyJson, strategyPath, versionId;
import 'support/fakes.dart';
import 'version_review_test.dart' show decisionPath, meId, reviewJson, versionPath;

const plansPath = '/v1/guided-start/plans';
const planId = 'gst_01jg2m4t6y8a0c2e4g6j8m0p2r';
const planPath = '$plansPath/$planId';

Map<String, dynamic> candidateJson(String id, {required String status, bool? suitable, String market = 'SHARES'}) => {
  'candidate_id': id,
  'market': market,
  'template_id': id,
  'title': 'Template $id',
  'description': 'Buys on a cross.',
  'risks': ['It loses in a market that goes sideways.'],
  'instrument_id': relianceId,
  'symbol': 'SIMETF',
  'strategy_id': strategyId,
  'strategy_version_id': versionId,
  'spec_hash': 'a' * 64,
  'status': status,
  if (suitable != null) ...{
    'suitable': suitable,
    'result_after_costs': inr('-120.50'),
    'costs': inr('40.25'),
    'return_pct': '-1.2050',
    'return_low_pct': '-6',
    'return_high_pct': '4',
    'buy_and_hold_return_pct': '3.1',
    'worst_fall_pct': '7.5',
    'worst_fall': inr('750.00'),
    'trades': 12,
    'attempts_before_this': 2,
    'data_source': 'SYNTHETIC',
  },
  'checks': [
    if (suitable != null)
      {'code': 'RESEARCH_GATE', 'passed': suitable, 'plain': suitable ? 'It beat holding.' : 'Holding did better.'},
  ],
  'simulated': true,
};

Map<String, dynamic> planJson({
  String status = 'DONE',
  String? outcome,
  String market = 'SHARES',
  String reason = 'The server says why.',
}) {
  final done = status == 'DONE';
  final passed = outcome == 'SUGGESTED';
  return {
    'guided_start_id': planId,
    'status': status,
    'request': {'amount': inr('10000'), 'max_loss_pct': '10'},
    'limits': {
      'capital': inr('10000'),
      'bot_capital': inr('9523.80'),
      'possible_loss': inr('1000.00'),
      'loss_limit': inr('500.00'),
      'stop_loss_pct': '5',
      'permission_days': 30,
      'statement': 'The limits aim at this loss. They cannot guarantee it.',
    },
    'rules_version': 'guided-start@1',
    'candidates': [
      candidateJson('one', status: done ? 'TESTED' : 'TESTING', suitable: done ? passed : null, market: market),
      candidateJson('two', status: done ? 'TESTED' : 'WAITING', suitable: done ? false : null, market: market),
    ],
    'candidates_tried': 2,
    'outcome': outcome,
    'suggested_candidate_id': passed ? 'one' : null,
    'practice_candidate_id': outcome == 'NONE_SUITABLE' ? 'two' : null,
    'plain_reason': reason,
    'notes': ['Past prices do not tell what comes next.'],
    'created_by': meId,
    'created_at': '2026-12-24T11:00:00Z',
    'finished_at': null,
    'simulated': true,
  };
}

void main() {
  late Map<String, dynamic>? review;
  late Map<String, dynamic> plan;
  late String savedHash;

  setUp(() {
    review = null;
    plan = planJson(outcome: 'SUGGESTED');
    savedHash = 'a' * 64;
  });

  Map<String, dynamic> strategy() {
    final json = strategyJson();
    return {
      ...json,
      'versions': [
        {
          ...(json['versions'] as List).single as Map<String, dynamic>,
          'created_by': meId,
          'spec_hash': savedHash,
          'review': review,
        },
      ],
    };
  }

  Map<String, dynamic> body(FakeServer server, String path) =>
      jsonDecode(server.calls(path).lastWhere((r) => r.method != 'GET').body) as Map<String, dynamic>;

  int posts(FakeServer server, String path) => server.calls(path).where((r) => r.method == 'POST').length;

  Future<FakeServer> open(
    WidgetTester tester, {
    List<String> roles = const ['RETAIL_TRADER'],
    void Function(FakeServer)? arrange,
    String start = Strings.guidedStart,
  }) async {
    tester.view.physicalSize = const Size(400, 4600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final server = t.server;
    server.me['membership'] = {...server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    server.answers.addAll({
      'POST $plansPath': (_) => plan,
      'GET $planPath': (_) => plan,
      strategyPath: (_) => strategy(),
      versionPath: (_) => {
        'strategy_id': strategyId,
        'name': 'Template one',
        'kind': 'TREND_FOLLOWING',
        'status': 'DRAFT',
        'version': (strategy()['versions'] as List).single,
        'summary': 'Buy on a cross, sell on the way back.',
      },
      'POST $decisionPath': (_) {
        review = reviewJson(independent: false);
        return strategy();
      },
      for (final path in ['/v1/backtests', '/v1/research/evaluations'])
        path: (_) => {'items': <Object>[], 'simulated': true},
      'GET /v1/bots': (_) => {'items': <Object>[]},
      'POST /v1/bots': (_) => botJson(state: 'STOPPED'),
      'POST $botPath/start': (_) => botJson(),
      'GET $botPath': (_) => botJson(),
    });
    arrange?.call(server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.bots);
    await tester.tap(find.text(start));
    await settle(tester);
    return server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Future<void> ask(WidgetTester tester, {String amount = '10,000'}) async {
    await tester.enterText(find.widgetWithText(TextField, Strings.guidedAmount), amount);
    await settle(tester);
    await tap(tester, find.text(Strings.guidedTest));
  }

  Future<void> confirm(WidgetTester tester, {String button = Strings.guidedStartBot}) async {
    await tap(tester, find.byType(Checkbox));
    await tap(tester, find.widgetWithText(FilledButton, button));
  }

  testWidgets('two answers are sent, and the answer shows the limits in rupees as the server set them', (tester) async {
    final server = await open(tester);
    await tap(tester, find.text(Strings.guidedLosses['5']!));
    await ask(tester);
    expect(body(server, plansPath), {'amount': inr('10000'), 'max_loss_pct': '5', 'market': null});
    for (final text in ['10000 INR', '1000.00 INR', '500.00 INR', '5% below its cost', 'The server says why.']) {
      expect(find.text(text), findsOneWidget);
    }
    expect(find.text('The limits aim at this loss. They cannot guarantee it.'), findsOneWidget);
    expect(find.text('Past prices do not tell what comes next.'), findsOneWidget);
    // Looking at a plan starts nothing.
    expect(posts(server, '/v1/bots') + posts(server, '/v1/mandates') + posts(server, decisionPath), 0);
  });

  testWidgets('every strategy that was tried is shown with the check it failed and its loss', (tester) async {
    await open(tester);
    await ask(tester);
    expect(find.text(Strings.guidedTried(2)), findsOneWidget);
    expect(find.text('It beat holding.'), findsOneWidget);
    expect(find.text('Holding did better.'), findsOneWidget);
    await tap(tester, find.text(Strings.guidedFigures).last);
    expect(find.text('\u2212120.50 INR'), findsOneWidget);
    expect(find.text('750.00 INR (7.5%)'), findsOneWidget);
    expect(find.text(Strings.syntheticWarning), findsOneWidget);
  });

  testWidgets('a long list shows each outcome, and the checks and figures on request', (tester) async {
    plan['candidates'] = [
      (plan['candidates'] as List).first,
      for (var n = 0; n < 19; n++) candidateJson('other $n', status: 'TESTED', suitable: false, market: 'CRYPTO_SPOT'),
    ];
    plan['candidates_tried'] = 20;
    await open(tester);
    await ask(tester);
    expect(find.text(Strings.guidedTried(20)), findsOneWidget);
    // The one suggested shows its checks. Every other says that it did not pass.
    expect(find.text('It beat holding.'), findsOneWidget);
    expect(find.text(Strings.guidedNotPassed), findsNWidgets(19));
    expect(find.text('Holding did better.'), findsNothing);
    await tap(tester, find.text(Strings.guidedChecksAndFigures).first);
    expect(find.text('Holding did better.'), findsOneWidget);
    expect(find.text(Strings.syntheticWarning), findsOneWidget);
  });

  testWidgets('the answer is shown from its top', (tester) async {
    await open(tester);
    tester.view.physicalSize = const Size(400, 700);
    await settle(tester);
    await tester.ensureVisible(find.text(Strings.guidedTest));
    await settle(tester);
    await tap(tester, find.text(Strings.guidedTest));
    expect(tester.getTopLeft(find.text(Strings.guidedLimits)).dy, lessThan(300));
  });

  testWidgets('with text twice as large on a small phone nothing is cut off, the simulated label included', (
    tester,
  ) async {
    await open(tester);
    tester.platformDispatcher.textScaleFactorTestValue = 2;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    tester.view.physicalSize = const Size(320, 9000);
    await settle(tester);
    await tap(tester, find.text(Strings.guidedTest));
    await tap(tester, find.text(Strings.guidedFigures).last);
    await tap(tester, find.text(Strings.guidedContinue));
    final label = tester.getRect(find.textContaining(Strings.paperOnly).last);
    expect(label.left, greaterThanOrEqualTo(0));
    expect(label.right, lessThanOrEqualTo(320));
    // An overflow anywhere fails the test by itself.
  });

  testWidgets('it follows the tests until the server has decided', (tester) async {
    plan = planJson(status: 'TESTING');
    final server = await open(tester);
    await tester.enterText(find.widgetWithText(TextField, Strings.guidedAmount), '10000');
    await tester.pump();
    await tester.tap(find.text(Strings.guidedTest));
    for (var i = 0; i < 12; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 15)));
      await tester.pump(const Duration(milliseconds: 400));
    }
    expect(find.text(Strings.guidedTesting(0, 2)), findsOneWidget);
    expect(find.text(Strings.guidedWaiting), findsOneWidget);
    expect(find.text(Strings.guidedContinue), findsNothing);
    expect(server.calls(planPath).length, greaterThan(1));

    plan = planJson(outcome: 'SUGGESTED');
    await settle(tester);
    expect(find.text(Strings.guidedTesting(0, 2)), findsNothing);
    expect(find.text(Strings.guidedContinue), findsOneWidget);
    // Decided is decided: it does not go on asking.
    final asked = server.calls(planPath).length;
    await tester.pump(const Duration(seconds: 5));
    expect(server.calls(planPath).length, asked);
  });

  testWidgets('one confirmation approves, permits, makes and starts, with the server’s limits', (tester) async {
    final server = await open(tester);
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    expect(find.text('Buy on a cross, sell on the way back.'), findsOneWidget);
    expect(find.text(Strings.evidenceCard), findsOneWidget);
    // Approving one's own rules is said to be that.
    expect(find.text(Strings.guidedConfirmAlone(30, '10000 INR', '500.00 INR')), findsOneWidget);
    // Nothing goes on before the box is ticked.
    await tap(tester, find.widgetWithText(FilledButton, Strings.guidedStartBot));
    expect(posts(server, decisionPath), 0);

    await confirm(tester);
    expect(body(server, decisionPath), {'spec_hash': 'a' * 64, 'decision': 'APPROVE', 'note': Strings.guidedNote});
    final terms = body(server, '/v1/mandates');
    expect(terms['max_capital'], inr('10000'));
    expect(terms['max_loss'], inr('500.00'));
    expect(terms['mode'], 'PAPER');
    expect(terms['strategy_version_ids'], [versionId]);
    final days = DateTime.parse(terms['expires_at'] as String).difference(DateTime.now()).inHours / 24;
    expect(days, closeTo(30, 0.1));
    final bot = body(server, '/v1/bots');
    expect(bot['name'], 'Guided: Template one on SIMETF');
    // Its own budget, not the permission: a full buy must still fit inside that.
    expect(bot['parameters'], {'capital': inr('9523.80')});
    expect((bot['schedule'] as Map)['kind'], 'MARKET_HOURS');
    expect(posts(server, '$botPath/start'), 1);
    // It ends on the running bot.
    expect(find.text('Practice bot'), findsWidgets);
    expect(find.text('Running'), findsOneWidget);
  });

  testWidgets('a crypto bot looks at its market all the time', (tester) async {
    plan = planJson(outcome: 'SUGGESTED', market: 'CRYPTO_SPOT');
    final server = await open(tester);
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    await confirm(tester);
    expect((body(server, '/v1/bots')['schedule'] as Map)['kind'], 'CONTINUOUS');
  });

  testWidgets('when none is suitable that is the answer, and practice is only offered on request', (tester) async {
    plan = planJson(outcome: 'NONE_SUITABLE', reason: 'None of the 2 strategies passed.');
    final server = await open(tester);
    await ask(tester);
    expect(find.text(Strings.guidedNone), findsOneWidget);
    expect(find.text('None of the 2 strategies passed.'), findsOneWidget);
    expect(find.text(Strings.guidedSuggested), findsNothing);
    expect(find.text(Strings.guidedContinue), findsNothing);
    await tap(tester, find.text(Strings.guidedPracticeAsk));
    expect(find.text(Strings.guidedPracticeWarning), findsOneWidget);
    await confirm(tester, button: Strings.guidedStartPractice);
    expect(body(server, decisionPath)['note'], Strings.guidedPracticeNote);
    expect(body(server, '/v1/bots')['name'], 'Practice: Template two on SIMETF');
  });

  testWidgets('in an organisation nothing runs until a second person has approved', (tester) async {
    final server = await open(tester, roles: ['PORTFOLIO_MANAGER']);
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    expect(find.text(Strings.guidedConfirmTogether(30, '10000 INR', '500.00 INR')), findsOneWidget);
    await confirm(tester, button: Strings.guidedAskSecond);
    expect(find.text(Strings.guidedSecondPerson), findsOneWidget);
    expect(posts(server, decisionPath), 0);
    expect(posts(server, '/v1/mandates'), 1);
    expect(posts(server, '/v1/bots'), 0);

    // Only the rules are approved: it still waits, and asks for no second permission.
    review = reviewJson();
    await tap(tester, find.text(Strings.guidedCheckAgain));
    expect(find.text(Strings.guidedSecondPerson), findsOneWidget);
    server.mandates = [
      for (final m in server.mandates) {...m, 'status': 'APPROVED'},
    ];
    await tap(tester, find.text(Strings.guidedCheckAgain));
    expect(posts(server, '/v1/mandates'), 1);
    expect(posts(server, '/v1/bots'), 1);
    expect(posts(server, '$botPath/start'), 1);
  });

  testWidgets('after a failure it goes on where it stopped and makes nothing twice', (tester) async {
    final server = await open(tester);
    server.failing = {'$botPath/start'};
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    await confirm(tester);
    expect(find.textContaining(Strings.guidedMadeNotStarted), findsOneWidget);
    server.failing = {};
    await tap(tester, find.widgetWithText(FilledButton, Strings.guidedStartBot));
    expect(posts(server, decisionPath), 1);
    expect(posts(server, '/v1/mandates'), 1);
    expect(posts(server, '/v1/bots'), 1);
    expect(find.text('Running'), findsOneWidget);
  });

  testWidgets('leaving the confirmation and coming back goes on with the same permission and bot', (tester) async {
    final server = await open(tester);
    server.failing = {'$botPath/start'};
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    await confirm(tester);
    await tester.binding.handlePopRoute();
    await settle(tester);
    server.failing = {};
    await tap(tester, find.text(Strings.guidedContinue));
    await confirm(tester);
    expect(posts(server, '/v1/mandates'), 1);
    expect(posts(server, '/v1/bots'), 1);
    expect(find.text('Running'), findsOneWidget);
  });

  testWidgets('rules that are no longer the tested ones are not approved', (tester) async {
    final server = await open(tester);
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    savedHash = 'b' * 64;
    await confirm(tester);
    expect(find.text(Strings.guidedChanged), findsOneWidget);
    expect(posts(server, decisionPath) + posts(server, '/v1/mandates') + posts(server, '/v1/bots'), 0);
  });

  testWidgets('one bot too gets the account’s first limits with the same yes', (tester) async {
    final server = await open(
      tester,
      roles: ['RETAIL_TRADER', 'TENANT_ADMIN'],
      arrange: (server) => server.riskPolicy = null,
    );
    await ask(tester);
    await tap(tester, find.text(Strings.guidedContinue));
    expect(find.text(Strings.guidedFirstLimits), findsOneWidget);
    expect(server.requests.where((r) => r.method == 'PUT'), isEmpty);
    await confirm(tester);
    final changes = server.requests.where((r) => r.method != 'GET' && !r.url.path.endsWith('/plans')).toList();
    expect(changes.first.method, 'PUT');
    expect(changes.where((r) => r.method == 'PUT'), hasLength(1));
    expect(server.calls('$botPath/start'), hasLength(1));
  });

  testWidgets('no account is needed first: it is made once, with the money the person wants to use', (tester) async {
    final server = await open(
      tester,
      start: Strings.startWithTwoQuestions,
      arrange: (s) => s
        ..accounts = []
        ..dropOnce.add('POST $plansPath'),
    );
    expect(find.text(Strings.guidedMakesAccount), findsOneWidget);
    await ask(tester, amount: '25,00,000');
    expect(find.text(Strings.guidedRunsOn(Strings.guidedFirstAccountName)), findsOneWidget);
    await tap(tester, find.text(Strings.guidedTest));
    final made = server.calls('/v1/accounts').where((r) => r.method == 'POST').toList();
    expect(made, hasLength(1));
    expect(jsonDecode(made.single.body), containsPair('starting_cash', {'amount': '2500000', 'currency': 'INR'}));
    expect(find.text(Strings.guidedDecision), findsOneWidget);
  });

  testWidgets('a start that was left can be gone on with', (tester) async {
    final server = await open(
      tester,
      arrange: (s) => s.guidedStarts = [
        {
          'guided_start_id': planId,
          'status': 'DONE',
          'outcome': 'SUGGESTED',
          'created_at': '2026-12-24T09:00:00Z',
          'strategy_version_ids': <String>[],
          'autopilot_status': null,
          'simulated': true,
        },
      ],
    );
    expect(find.text(Strings.guidedGoOn), findsOneWidget);
    await tap(tester, find.text(Strings.guidedResume));
    expect(find.text(Strings.guidedDecision), findsOneWidget);
    expect(server.calls(plansPath).where((r) => r.method == 'POST'), isEmpty);
  });

  testWidgets('an unfinished test run is said, and nothing can be started from it', (tester) async {
    plan = planJson(status: 'FAILED', reason: 'The tests stopped. Please start again.');
    await open(tester);
    await ask(tester);
    expect(find.text(Strings.guidedStopped), findsOneWidget);
    expect(find.text(Strings.guidedContinue), findsNothing);
    await tap(tester, find.text(Strings.guidedAgain));
    expect(find.text(Strings.guidedQuestions), findsOneWidget);
  });
}
