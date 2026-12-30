// V3-01.10, V3-09.25 and V3-08.10, client side: after one confirmation a guided start runs by
// itself. The person agrees to rules they can read, inside the server's limits; the page then
// says what the platform does and why, and turns it off for good.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'bots_test.dart' show botJson;
import 'guided_start_test.dart' show candidateJson, planId, planJson, planPath, plansPath;
import 'strategies_test.dart' show inr, strategyId, strategyJson;
import 'support/fakes.dart';

const onPath = '$planPath/autopilot';
const offPath = '$planPath/autopilot/off';

/// Three strategies: two that were tested, and one that could not be.
const versions = {'one': 'stv_one', 'two': 'stv_two', 'three': 'stv_three'};

Map<String, dynamic> pilotJson({
  String status = 'ON',
  bool allowPractice = false,
  String? selected,
  bool practice = false,
  String plain = 'No strategy passes now, so nothing is bought.',
  String? tried,
  String? checked,
  List<Map<String, dynamic>> results = const [],
}) => {
  'status': status,
  'allow_practice': allowPractice,
  'selected_candidate_id': selected,
  'practice': practice,
  'plain': plain,
  'turned_on_at': '2026-12-24T11:05:00Z',
  'ends_at': '2027-01-23T11:05:00Z',
  'turned_off_at': status == 'OFF' ? '2026-12-26T08:00:00Z' : null,
  'valid_until': '2026-12-27T11:05:00Z',
  'last_tried_at': tried,
  'last_checked_at': checked,
  'checks_made': checked == null ? 0 : 1,
  'results': results,
  'changes': [
    {
      'at': '2026-12-25T11:05:00Z',
      'candidate_id': null,
      'practice': false,
      'plain': 'It no longer passes its test.',
      'simulated': true,
    },
    {
      'at': '2026-12-24T11:05:00Z',
      'candidate_id': 'one',
      'practice': false,
      'plain': 'Turned on. It passed its test.',
      'simulated': true,
    },
  ],
  'simulated': true,
};

void main() {
  late Map<String, dynamic> plan;
  late List<Map<String, dynamic>> bots;

  /// Bots of others that the server lists first, on a page of their own.
  late List<Map<String, dynamic>> newer;

  Map<String, dynamic> planWith(String outcome, {String market = 'SHARES'}) {
    final json = planJson(outcome: outcome, market: market);
    Map<String, dynamic> tested(Map<String, dynamic> c) => {
      ...c,
      'strategy_version_id': versions[c['candidate_id']],
      'backtest_id': 'bt_${c['candidate_id']}',
    };
    return {
      ...json,
      'candidates': [
        for (final c in json['candidates'] as List) tested(c as Map<String, dynamic>),
        {...candidateJson('three', status: 'NOT_TESTED'), 'strategy_version_id': versions['three']},
      ],
    };
  }

  setUp(() {
    plan = planWith('SUGGESTED');
    bots = [];
    newer = [];
  });

  Map<String, dynamic> made(Map<String, dynamic> asked) => {
    ...botJson(state: 'STOPPED'),
    ...asked,
    'bot_id': 'bot_${asked['strategy_version_id']}',
  };

  Future<FakeServer> open(
    WidgetTester tester, {
    List<String> roles = const ['RETAIL_TRADER'],
    void Function(FakeServer)? arrange,
  }) async {
    tester.view.physicalSize = const Size(400, 6000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final server = t.server;
    server.me['membership'] = {...server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    Map<String, dynamic> lastBody(String path) =>
        jsonDecode(server.calls(path).lastWhere((r) => r.method == 'POST').body) as Map<String, dynamic>;
    server.answers.addAll({
      'POST $plansPath': (_) => plan,
      'GET $planPath': (_) => plan,
      'POST $onPath': (_) =>
          plan = {...plan, 'autopilot': pilotJson(allowPractice: lastBody(onPath)['allow_practice'] as bool)},
      'POST $offPath': (_) => plan = {...plan, 'autopilot': pilotJson(status: 'OFF', plain: 'You turned it off.')},
      // The plan's own bots are on the second page, behind newer ones.
      'GET /v1/bots': (query) =>
          newer.isNotEmpty && query['cursor'] == null ? {'items': newer, 'next_cursor': 'bot_older'} : {'items': bots},
      'POST /v1/bots': (_) {
        final bot = made(lastBody('/v1/bots'));
        bots = [...bots, bot];
        return bot;
      },
      '/v1/strategies/$strategyId': (_) => strategyJson(),
      for (final path in ['/v1/backtests', '/v1/research/evaluations'])
        path: (_) => {'items': <Object>[], 'simulated': true},
      for (final id in versions.values) ...{
        '/v1/strategy-versions/$id': (_) => {
          'strategy_id': strategyId,
          'name': 'Template',
          'kind': 'TREND_FOLLOWING',
          'status': 'DRAFT',
          'version': {...(strategyJson()['versions'] as List).single as Map, 'strategy_version_id': id},
          'summary': 'The saved rules of $id in words.',
        },
        'POST /v1/strategy-versions/$id/decision': (_) => strategyJson(),
        'GET /v1/bots/bot_$id': (_) => bots.firstWhere((b) => b['bot_id'] == 'bot_$id'),
        'POST /v1/bots/bot_$id/start': (_) {
          bots = [
            for (final b in bots) b['bot_id'] == 'bot_$id' ? {...b, 'state': 'RUNNING'} : b,
          ];
          return bots.firstWhere((b) => b['bot_id'] == 'bot_$id');
        },
      },
    });
    arrange?.call(server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.bots);
    return server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Future<FakeServer> ask(
    WidgetTester tester, {
    List<String> roles = const ['RETAIL_TRADER'],
    void Function(FakeServer)? arrange,
  }) async {
    final server = await open(tester, roles: roles, arrange: arrange);
    await tap(tester, find.text(Strings.guidedStart));
    await tap(tester, find.text(Strings.guidedTest));
    return server;
  }

  /// Opens the page of a bot of the plan, and from there its autopilot.
  Future<FakeServer> openRunning(
    WidgetTester tester,
    Map<String, dynamic> pilot, {
    void Function(FakeServer)? arrange,
  }) async {
    plan = {...plan, 'autopilot': pilot};
    if (bots.isEmpty) {
      bots = [
        for (final (at, id) in ['one', 'two'].indexed)
          {
            ...botJson(),
            'bot_id': 'bot_${versions[id]}',
            'name': 'Autopilot: Template $id',
            'strategy_version_id': versions[id],
            'guided_start_id': planId,
            'stand_by_reason': at == 1 ? 'It did not pass the last test.' : null,
          },
      ];
    }
    final server = await open(
      tester,
      arrange: (server) {
        final account = {...server.accounts.single, 'account_id': bots.first['account_id']};
        server.accounts = [account];
        server.answers['GET /v1/accounts/${account['account_id']}'] = (_) => account;
        arrange?.call(server);
      },
    );
    await tap(tester, find.text(bots.first['name'] as String));
    await tap(tester, find.text(Strings.botAutopilot));
    return server;
  }

  List<http.Request> posts(FakeServer server, String path) => [
    for (final r in server.calls(path))
      if (r.method == 'POST' && r.url.path.endsWith(path)) r,
  ];

  Map<String, dynamic> body(http.Request request) => jsonDecode(request.body) as Map<String, dynamic>;

  String decision(String id) => '/v1/strategy-versions/${versions[id]}/decision';

  Finder box(String label) => find.widgetWithText(CheckboxListTile, label);

  Future<void> turnOn(WidgetTester tester) async {
    await tap(tester, box(Strings.autopilotAgree));
    await tap(tester, find.text(Strings.autopilotTurnOn));
  }

  testWidgets('one confirmation approves, permits, turns on, then makes and starts a bot for each', (tester) async {
    final server = await ask(tester);
    // It is the offer; one bot of the person's own choice comes only on request.
    expect(find.text(Strings.autopilotOffer), findsOneWidget);
    expect(find.text(Strings.guidedContinue), findsNothing);
    await tap(tester, find.text(Strings.autopilotRules(2)));
    expect(find.text('The saved rules of stv_one in words.'), findsOneWidget);
    expect(find.text('The saved rules of stv_two in words.'), findsOneWidget);
    expect(find.text('The saved rules of stv_three in words.'), findsNothing);
    expect(find.text(Strings.autopilotLimits('10000 INR', '500.00 INR')), findsOneWidget);
    // Nothing goes on before the box is ticked.
    await tap(tester, find.text(Strings.autopilotTurnOn));
    expect(posts(server, onPath), isEmpty);

    await turnOn(tester);
    expect(body(posts(server, decision('one')).single), {
      'spec_hash': 'a' * 64,
      'decision': 'APPROVE',
      // This one passed and that one did not, and each approval says which.
      'note': Strings.guidedNote,
    });
    expect(body(posts(server, decision('two')).single)['note'], Strings.autopilotNote);
    expect(posts(server, decision('three')), isEmpty);
    final terms = body(posts(server, '/v1/mandates').single);
    expect(terms['strategy_version_ids'], ['stv_one', 'stv_two']);
    expect(terms['instrument_ids'], [relianceId]);
    expect(terms['max_capital'], inr('10000'));
    expect(terms['max_loss'], inr('500.00'));
    expect(terms['mode'], 'PAPER');
    final last = DateTime.now().toUtc().add(const Duration(days: 30)).toIso8601String().substring(0, 10);
    expect(terms['expires_at'], '${last}T23:59:59.000Z');
    expect(body(posts(server, onPath).single), {'allow_practice': false});
    final asked = [for (final r in posts(server, '/v1/bots')) body(r)];
    expect(
      [for (final b in asked) b['name']],
      ['Autopilot: Template one on SIMETF', 'Autopilot: Template two on SIMETF'],
    );
    for (final bot in asked) {
      expect(bot['guided_start_id'], planId);
      expect(bot['parameters'], {'capital': inr('9523.80')});
      expect((bot['schedule'] as Map)['kind'], 'MARKET_HOURS');
    }
    // Without the autopilot the server refuses a bot of the plan, so it is on before the first.
    final order = [
      for (final r in server.requests)
        if (r.method == 'POST') r.url.path,
    ];
    expect(order.indexWhere((p) => p.endsWith(onPath)), lessThan(order.indexWhere((p) => p.endsWith('/v1/bots'))));
    for (final id in ['stv_one', 'stv_two']) {
      expect(posts(server, '/v1/bots/bot_$id/start'), hasLength(1));
    }
    // It ends on the autopilot, which says that waiting is what it does.
    expect(find.text(Strings.autopilotOn), findsOneWidget);
    expect(find.text(Strings.autopilotCash), findsOneWidget);
    expect(find.text('No strategy passes now, so nothing is bought.'), findsOneWidget);
    expect(find.text(Strings.autopilotUnfinished), findsNothing);
    expect(find.text(Strings.autopilotOffer), findsNothing);
  });

  testWidgets('a strategy that trades several coins gets all of them in the permission and in its bot', (tester) async {
    const other = 'ins_01jg2m4t6y8a0c2e4g6j8m0p2s';
    plan = {
      ...plan,
      'rules_version': 'guided-start@4',
      'candidates': [
        for (final c in plan['candidates'] as List)
          {
            ...c as Map<String, dynamic>,
            'symbol': 'BTCINR, ETHINR',
            'instrument_ids': [relianceId, other],
          },
      ],
    };
    final server = await ask(tester);
    await turnOn(tester);
    expect(body(posts(server, '/v1/mandates').single)['instrument_ids'], unorderedEquals([relianceId, other]));
    final asked = [for (final r in posts(server, '/v1/bots')) body(r)];
    expect(asked, hasLength(2));
    for (final bot in asked) {
      expect(bot['instrument_ids'], [relianceId, other]);
      expect(bot['name'], endsWith('on BTCINR, ETHINR'));
    }
  });

  testWidgets('practice is a choice of its own and shows in the approvals and names', (tester) async {
    plan = planWith('NONE_SUITABLE', market: 'CRYPTO_SPOT');
    final server = await ask(tester);
    expect(find.text(Strings.guidedNone), findsOneWidget);
    await tap(tester, box(Strings.autopilotPractice));
    await turnOn(tester);
    expect(body(posts(server, onPath).single), {'allow_practice': true});
    for (final id in ['one', 'two']) {
      expect(body(posts(server, decision(id)).single)['note'], Strings.autopilotPracticeNote);
    }
    final bot = body(posts(server, '/v1/bots').first);
    expect(bot['name'], 'Autopilot, practice allowed: Template one on SIMETF');
    expect((bot['schedule'] as Map)['kind'], 'CONTINUOUS');
  });

  testWidgets('one bot of the person’s own choice stays possible', (tester) async {
    final server = await ask(tester);
    await tap(tester, find.text(Strings.autopilotOneBot));
    expect(find.text(Strings.autopilotOffer), findsNothing);
    await tap(tester, find.text(Strings.guidedContinue));
    expect(find.text(Strings.guidedStartBot), findsWidgets);
    expect(posts(server, onPath), isEmpty);
  });

  testWidgets('in an organisation it is not offered: a second person approves there', (tester) async {
    await ask(tester, roles: ['PORTFOLIO_MANAGER']);
    expect(find.text(Strings.autopilotOffer), findsNothing);
    expect(find.text(Strings.guidedContinue), findsOneWidget);
  });

  testWidgets('without the rules in words there is nothing to agree to', (tester) async {
    final server = await ask(tester, arrange: (s) => s.failing = {'/v1/strategy-versions/stv_two'});
    expect(find.text(Strings.autopilotNotLoaded), findsOneWidget);
    expect(find.text(Strings.autopilotTurnOn), findsNothing);
    server.failing = {};
    await tap(tester, find.text(Strings.retry));
    expect(find.text(Strings.autopilotTurnOn), findsOneWidget);
  });

  testWidgets('an account without limits gets careful ones with the same one yes, before anything else', (
    tester,
  ) async {
    final server = await open(tester, roles: ['RETAIL_TRADER', 'TENANT_ADMIN'], arrange: (s) => s.riskPolicy = null);
    await tap(tester, find.text(Strings.guidedStart));
    await tap(tester, find.text(Strings.guidedTest));
    expect(find.text(Strings.guidedFirstLimits), findsOneWidget);
    // The figures stand open beside the confirmation: nothing has to be unfolded to see them.
    expect(find.text(Strings.guidedLimitsYouApprove), findsOneWidget);
    expect(find.text('Largest single order'), findsOneWidget);
    expect(server.requests.where((r) => r.method == 'PUT'), isEmpty);
    server.dropOnce.add('POST /v1/mandates');
    await turnOn(tester);
    // The limits are set and stay so; what is left goes on without setting them again.
    expect(find.text(Strings.guidedFirstLimits), findsNothing);
    await tap(tester, find.text(Strings.autopilotTurnOn));
    final changes = server.requests.where((r) => r.method != 'GET' && !r.url.path.endsWith('/plans')).toList();
    expect(changes.first.method, 'PUT');
    expect(changes.first.headers['If-Match'], '"0"');
    expect(changes.where((r) => r.method == 'PUT'), hasLength(1));
    expect(bots, isNotEmpty);
  });

  testWidgets('without risk limits it cannot be turned on by a person who may not set any', (tester) async {
    final server = await open(tester);
    await tap(tester, find.text(Strings.guidedStart));
    // Removed since the page was opened: they are read again with the plan.
    server.riskPolicy = null;
    await tap(tester, find.text(Strings.guidedTest));
    expect(find.text(Strings.guidedNoLimits), findsOneWidget);
    await turnOn(tester);
    expect(server.requests.where((r) => r.url.path.contains('/decision')), isEmpty);
    await tap(tester, find.text(Strings.guidedToRisk));
    expect(find.text(Strings.risk), findsWidgets);
  });

  testWidgets('a limit on one order below what a bot can ask for is said before turning on', (tester) async {
    plan = {
      ...plan,
      'candidates': [
        for (final c in plan['candidates'] as List) {...c as Map<String, dynamic>, 'largest_order': inr('60000.00')},
      ],
    };
    final server = await ask(tester);
    // The account allows 50000 for one order, and a bot of this plan can ask for 60000.
    expect(find.textContaining('the risk check would refuse it'), findsOneWidget);
    expect(find.textContaining('The guided start does not change limits that are already set.'), findsOneWidget);
    expect(server.requests.where((r) => r.url.path.contains('/v1/risk') && r.method != 'GET'), isEmpty);
    await tap(tester, find.text(Strings.guidedChangeLimits));
    expect(find.text(Strings.risk), findsWidgets);
  });

  testWidgets('a limit on one order that fits the bots is not mentioned', (tester) async {
    plan = {
      ...plan,
      'candidates': [
        for (final c in plan['candidates'] as List) {...c as Map<String, dynamic>, 'largest_order': inr('50000.00')},
      ],
    };
    await ask(tester);
    expect(find.text(Strings.autopilotOffer), findsOneWidget);
    expect(find.textContaining('the risk check would refuse it'), findsNothing);
  });

  testWidgets('a refusal before the first bot takes the permission back', (tester) async {
    final server = await ask(tester, arrange: (s) => s.refusing = {'POST $onPath'});
    await turnOn(tester);
    expect(find.text('Not allowed.'), findsOneWidget);
    expect(find.text(Strings.guidedKept), findsOneWidget);
    expect(server.mandates.single['status'], 'REVOKED');
    expect(posts(server, '/v1/bots'), isEmpty);
    // The next press asks for a new permission.
    server.refusing = {};
    await tap(tester, find.text(Strings.autopilotTurnOn));
    expect(posts(server, '/v1/mandates'), hasLength(2));
    expect(find.text(Strings.autopilotOn), findsOneWidget);
  });

  testWidgets('a lost connection keeps the permission, and the same request is sent again', (tester) async {
    final server = await ask(tester, arrange: (s) => s.dropOnce.add('POST $onPath'));
    await turnOn(tester);
    expect(find.text(Strings.guidedKept), findsOneWidget);
    expect(server.mandates.single['status'], 'APPROVED');
    await tap(tester, find.text(Strings.autopilotTurnOn));
    expect(posts(server, '/v1/mandates'), hasLength(1));
    final keys = {for (final r in posts(server, onPath)) r.headers['Idempotency-Key']};
    expect(posts(server, onPath), hasLength(2));
    expect(keys, hasLength(1));
    expect(find.text(Strings.autopilotOn), findsOneWidget);
  });

  testWidgets('a bot that cannot be started does not stop the others, and the setup can be finished', (tester) async {
    final server = await ask(tester, arrange: (s) => s.failing = {'/v1/bots/bot_stv_one/start'});
    await turnOn(tester);
    expect(posts(server, '/v1/bots/bot_stv_two/start'), hasLength(1));
    expect(find.text(Strings.autopilotOn), findsOneWidget);
    expect(find.text(Strings.autopilotUnfinished), findsOneWidget);
    server.failing = {};
    await tap(tester, find.text(Strings.autopilotFinish));
    expect(find.text(Strings.autopilotUnfinished), findsNothing);
    expect(posts(server, '/v1/bots'), hasLength(2));
    expect(posts(server, '/v1/mandates'), hasLength(1));
    expect(posts(server, '/v1/bots/bot_stv_two/start'), hasLength(1));
    expect([for (final b in bots) b['state']], ['RUNNING', 'RUNNING']);
  });

  testWidgets('a setup that was cut off is finished later with the permission its first bot has', (tester) async {
    newer = [botJson()];
    bots = [
      {
        ...botJson(state: 'STOPPED', reason: 'You stopped it.'),
        'bot_id': 'bot_stv_one',
        'name': 'Autopilot: Template one',
        'strategy_version_id': 'stv_one',
        'mandate_id': 'mnd_first',
        'guided_start_id': planId,
      },
    ];
    final server = await openRunning(tester, pilotJson(allowPractice: true));
    expect(find.text(Strings.autopilotUnfinished), findsOneWidget);
    await tap(tester, find.text(Strings.autopilotFinish));
    expect(posts(server, '/v1/mandates'), isEmpty);
    final bot = body(posts(server, '/v1/bots').single);
    expect(bot['strategy_version_id'], 'stv_two');
    expect(bot['mandate_id'], 'mnd_first');
    // Practice stays as it was chosen, and a bot somebody stopped is left alone.
    expect(body(posts(server, onPath).single), {'allow_practice': true});
    expect(posts(server, '/v1/bots/bot_stv_one/start'), isEmpty);
    expect(find.text(Strings.autopilotUnfinished), findsNothing);
  });

  testWidgets('a permission approved on an earlier visit that no bot uses is taken, not doubled', (tester) async {
    final server = await ask(tester, arrange: (s) => s.failing = {onPath});
    await turnOn(tester);
    expect(posts(server, '/v1/mandates'), hasLength(1));
    // The person leaves, comes back and tests again: new steps, the same terms.
    await tap(tester, find.text(Strings.guidedAgain));
    await tap(tester, find.text(Strings.guidedTest));
    server.failing = {};
    await turnOn(tester);
    expect(posts(server, '/v1/mandates'), hasLength(1));
    expect(body(posts(server, '/v1/bots').first)['mandate_id'], server.mandates.single['mandate_id']);
  });

  testWidgets('it says what it does, what the last check showed and what it changed', (tester) async {
    await openRunning(
      tester,
      pilotJson(
        selected: 'one',
        practice: true,
        plain: 'Its bot may buy.',
        checked: '2026-12-25T11:05:00Z',
        tried: '2026-12-26T05:05:00Z',
        results: [
          {
            'candidate_id': 'one',
            'suitable': true,
            'plain': 'It beat holding.',
            'worst_fall_pct': '4.20',
            'simulated': true,
          },
          {'candidate_id': 'two', 'suitable': null, 'plain': 'No new prices came.', 'simulated': true},
        ],
      ),
    );
    final now = find.ancestor(of: find.text('Its bot may buy.'), matching: find.byType(Card));
    for (final text in [
      Strings.autopilotOn,
      Strings.autopilotPracticeChip,
      'Template one on SIMETF',
      '2026-12-25 11:05:00 UTC',
      '2026-12-27 11:05:00 UTC',
      '2027-01-23 11:05:00 UTC',
      Strings.autopilotLate(DateTime.utc(2026, 12, 26, 5, 5)),
      Strings.autopilotLuck,
    ]) {
      expect(
        find.descendant(of: now, matching: find.text(text)),
        findsOneWidget,
        reason: text,
      );
    }
    expect(find.text(Strings.autopilotFall('4.2%')), findsOneWidget);
    // A test that could not be repeated is neither a pass nor a failure.
    final checks = find.ancestor(of: find.text('No new prices came.'), matching: find.byType(Card));
    expect(find.descendant(of: checks, matching: find.text(Strings.unknownAmount)), findsOneWidget);
    expect(find.descendant(of: checks, matching: find.text(Strings.guidedNotPassed)), findsNothing);
    // Newest first, as the server lists it.
    expect(
      tester.getTopLeft(find.text('It no longer passes its test.')).dy,
      lessThan(tester.getTopLeft(find.text('Turned on. It passed its test.')).dy),
    );
    expect(find.text('It did not pass the last test.'), findsOneWidget);
  });

  testWidgets('V3-14.03: a line about prices not for sharing stays with the plan and its daily check', (tester) async {
    const line = 'Worked out from CoinDCX prices. Not for sharing.';
    plan = {...plan, 'sharing_notice': line};
    await openRunning(
      tester,
      pilotJson(
        results: [
          {'candidate_id': 'one', 'suitable': false, 'plain': 'Holding did better.', 'simulated': true},
        ],
      ),
    );
    expect(find.text(line), findsNWidgets(2));
  });

  testWidgets('it is turned off for good only after a second look', (tester) async {
    final server = await openRunning(tester, pilotJson());
    await tap(tester, find.text(Strings.autopilotTurnOff));
    expect(find.text(Strings.autopilotOffDetail), findsOneWidget);
    await tap(tester, find.text(Strings.autopilotKeep));
    expect(posts(server, offPath), isEmpty);
    await tap(tester, find.text(Strings.autopilotTurnOff));
    await tap(tester, find.text(Strings.autopilotOffForGood));
    expect(posts(server, offPath), hasLength(1));
    expect(find.text(Strings.autopilotOff), findsOneWidget);
    expect(find.text(Strings.autopilotEnded), findsOneWidget);
    expect(find.text('2026-12-26 08:00:00 UTC'), findsOneWidget);
    expect(find.text(Strings.autopilotTurnOff), findsNothing);
  });

  testWidgets('once off it is never shown as on again because reading it failed', (tester) async {
    final server = await openRunning(tester, pilotJson());
    await tap(tester, find.text(Strings.autopilotTurnOff));
    server.failing = {planPath};
    await tap(tester, find.text(Strings.autopilotOffForGood));
    expect(find.text(Strings.autopilotOff), findsOneWidget);
    expect(find.text(Strings.autopilotOn), findsNothing);
  });

  testWidgets('a bot of the plan that waits says so and why', (tester) async {
    bots = [
      {...botJson(), 'guided_start_id': planId, 'stand_by_reason': 'It did not pass the last test.'},
    ];
    await open(tester, arrange: (s) => s.answers['GET /v1/bots/${bots.single['bot_id']}'] = (_) => bots.single);
    expect(find.text(Strings.botWaiting), findsOneWidget);
    await tap(tester, find.text('Practice bot'));
    expect(find.text(Strings.botWaitingFor('It did not pass the last test.')), findsOneWidget);
    expect(find.text(Strings.botAutopilot), findsOneWidget);
  });

  testWidgets('with text twice as large on a small phone nothing is cut off', (tester) async {
    await ask(tester);
    tester.platformDispatcher.textScaleFactorTestValue = 2;
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    tester.view.physicalSize = const Size(320, 20000);
    await settle(tester);
    await tap(tester, find.text(Strings.autopilotRules(2)));
    await turnOn(tester);
    await tap(tester, find.text(Strings.autopilotTurnOff));
    expect(find.text(Strings.autopilotOffForGood), findsOneWidget);
    // An overflow anywhere fails the test by itself.
  });
}
