// V3-04.04, client side: writing rules and starting tests on the phone. The server reads the
// rules back before they can be saved, and a figure is sent exactly as it was typed.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strategies/spec.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/day_row.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const strategyId = 'str_01jg2m4t6y8a0c2e4g6j8m0p2r';
const versionId = 'stv_01jg2m4t6y8a0c2e4g6j8m0p2r';
const strategyPath = '/v1/strategies/$strategyId';

Map<String, Object> trendSpec({int fast = 20}) => {
  'spec_version': 1,
  'kind': 'TREND_FOLLOWING',
  'interval': '1d',
  'params': {
    'indicators': {
      'fast': {'type': 'EMA', 'period': fast},
    },
    'exit': {'value': null},
    'allocation_pct': '100',
  },
  'risk': {'stop_loss_pct': '8', 'take_profit_pct': null},
  'tunable': {
    'params.indicators.fast.period': [10, 20, 30],
  },
};

Map<String, Object> weightsSpec(Map<String, String> weights) => {
  'spec_version': 1,
  'kind': 'REBALANCING',
  'interval': '1d',
  'params': {'weights': weights, 'every_bars': 21},
};

Map<String, dynamic> parameter(String path, String label, String type, {String? low, String? high}) => {
  'path': path,
  'label': label,
  'help': null,
  'value_type': type,
  'minimum': low,
  'maximum': high,
  'choices': type == 'CHOICE' ? ['1h', '1d'] : null,
};

final templates = {
  'items': [
    {
      'template_id': 'trend',
      'kind': 'TREND_FOLLOWING',
      'title': 'Trend following',
      'description': 'Buy when a fast average crosses a slow one.',
      'spec': trendSpec(),
      'parameters': [
        parameter('params.indicators.fast.period', 'Fast average, bars', 'INTEGER', low: '2', high: '500'),
        parameter('params.allocation_pct', 'Share of the account to use', 'PERCENT', low: '1', high: '100'),
        parameter('risk.stop_loss_pct', 'Stop loss', 'PERCENT', low: '0.1', high: '50'),
        parameter('interval', 'Candle size', 'CHOICE'),
      ],
      'risks': ['Loses in sideways markets.'],
    },
    {
      'template_id': 'rebalance',
      'kind': 'REBALANCING',
      'title': 'Keep fixed shares',
      'description': 'Hold instruments in fixed shares.',
      'spec': weightsSpec({'ins_example_a': '60'}),
      'parameters': [parameter('params.weights', 'Target shares', 'DECIMAL')],
      'risks': ['Buys what falls.'],
    },
  ],
};

/// What the service offers for a goal, next to the templates.
final withGoals = {
  ...templates,
  'markets': [
    {
      'market': 'SHARES',
      'title': 'Indian shares',
      'asset_classes': ['EQUITY', 'ETF'],
      'currencies': ['INR'],
    },
    {
      'market': 'CRYPTO',
      'title': 'Crypto coins',
      'asset_classes': ['CRYPTO_SPOT'],
      'currencies': ['INR', 'USDT'],
    },
  ],
  'objectives': [
    {
      'objective': 'FOLLOW_RISES',
      'title': 'Follow a rise',
      'description': 'Buy once a price is already rising.',
      'kinds': ['TREND_FOLLOWING'],
    },
  ],
};

Map<String, dynamic> strategyJson({Map<String, Object>? spec, bool saved = true, String? heldFrom}) => {
  'strategy_id': strategyId,
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'name': 'Slow trend',
  'kind': (spec ?? trendSpec())['kind'],
  'status': 'DRAFT',
  'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'created_at': '2026-12-22T09:30:00Z',
  'draft_spec': spec ?? trendSpec(),
  'summary': 'Buy on a cross.',
  'holdout_from': heldFrom,
  'versions': [if (saved) versionJson(spec ?? trendSpec())],
};

Map<String, dynamic> versionJson(Map<String, Object> spec) => {
  'strategy_version_id': versionId,
  'strategy_id': strategyId,
  'version': 1,
  'spec': spec,
  'spec_hash': 'a' * 64,
  'sdk_version': 'strategy-sdk@1.0.0',
  'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'created_at': '2026-12-22T09:31:00Z',
};

Map<String, dynamic> previewJson({Map<String, Object>? spec, List<String> ignored = const [], String? issue}) => {
  'valid': issue == null,
  'kind': issue == null ? (spec ?? trendSpec())['kind'] : null,
  'spec': issue == null ? spec ?? trendSpec() : null,
  'spec_hash': issue == null ? 'c' * 64 : null,
  'summary': issue == null ? 'Buy when the average crosses.' : null,
  'issues': [
    if (issue != null) {'path': 'natural_language', 'message': issue, 'code': 'nothing_understood'},
  ],
  'understood': <String>[],
  'not_understood': ignored,
  'drafted_by': 'client',
};

Map<String, dynamic> costModel(String version, String title, {String currency = 'INR'}) => {
  'version': version,
  'title': title,
  'currency': currency,
  'asset_classes': ['EQUITY', 'ETF'],
  'components': <Object>[],
  'assumptions': ['Zero brokerage on delivery trades.'],
  'source_note': null,
  'checked_on': null,
  'model_hash': 'a' * 64,
};

final queued = {
  'backtest_id': 'bt_1',
  'strategy_id': strategyId,
  'status': 'QUEUED',
  'request': {
    'strategy_version_id': versionId,
    'instrument_ids': [relianceId],
    'from': '2024-01-01T00:00:00Z',
    'to': '2026-01-01T00:00:00Z',
    'initial_capital': {'amount': '100000', 'currency': 'INR'},
    'cost_model_version': 'delivery-v1',
    'mode': 'WALK_FORWARD',
  },
  'folds': null,
  'created_at': '2026-12-22T10:00:00Z',
  'simulated': true,
};

void main() {
  Future<FakeServer> start(
    WidgetTester tester, {
    Map<String, dynamic>? strategy,
    void Function(FakeServer server)? prepare,
  }) async {
    tester.view.physicalSize = const Size(420, 3600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    var current = strategy ?? strategyJson();
    t.server.answers.addAll({
      'GET /v1/strategies': (_) => {
        'items': [if (strategy != null) current],
      },
      'POST /v1/strategies': (_) => current,
      strategyPath: (_) => current,
      '$strategyPath/versions': (_) {
        current = strategyJson(spec: (current['draft_spec'] as Map).cast<String, Object>());
        return versionJson(trendSpec());
      },
      '/v1/strategy-templates': (_) => templates,
      '/v1/strategies/preview': (_) => previewJson(),
      '/v1/cost-models': (_) => {
        'items': [
          costModel('us-v1', 'US shares', currency: 'USD'),
          costModel('delivery-v1', 'Indian equity, delivery'),
          costModel('intraday-v1', 'Indian equity, intraday'),
        ],
      },
      'GET /v1/backtests': (_) => {'items': <Object>[], 'simulated': true},
      'POST /v1/backtests': (_) => queued,
      '/v1/backtests/bt_1': (_) => queued,
    });
    prepare?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.strategies);
    return t.server;
  }

  /// Like [settle], where a queued test keeps a progress bar or a timer going.
  Future<void> wait(WidgetTester tester) async {
    for (var i = 0; i < 8; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 15)));
      await tester.pump(const Duration(milliseconds: 200));
    }
  }

  Future<void> press(WidgetTester tester, String label) async {
    await tester.ensureVisible(find.text(label).last);
    await tester.pump();
    await tester.tap(find.text(label).last);
    await wait(tester);
  }

  Finder field(String label) => find.widgetWithText(TextField, label);

  Future<void> type(WidgetTester tester, String label, String text) async {
    await tester.enterText(field(label), text);
    await tester.pump();
  }

  Map<String, dynamic> sent(FakeServer server, String path, {int? of}) {
    final calls = [
      for (final call in server.calls(path))
        if (call.method == 'POST') call,
    ];
    if (of != null) expect(calls, hasLength(of));
    return jsonDecode(calls.last.body) as Map<String, dynamic>;
  }

  Future<void> useTemplate(WidgetTester tester, int index) async {
    await press(tester, Strings.newStrategy);
    await tester.tap(find.text(Strings.useThis).at(index));
    await wait(tester);
  }

  test('a value is replaced or removed without touching the original rules', () {
    final before = trendSpec();
    final after = writePath(writePath(before, 'params.indicators.fast.period', 9), 'risk.stop_loss_pct', null);
    expect(readPath(after, 'params.indicators.fast.period'), 9);
    expect(hasPath(after, 'risk.stop_loss_pct'), isFalse);
    expect(hasPath(after, 'params.exit.value'), isTrue);
    expect(before, trendSpec());
  });

  testWidgets('a template is changed, read back by the server, then saved with its first version', (tester) async {
    final server = await start(tester);
    await press(tester, Strings.newStrategy);
    expect(find.textContaining('Loses in sideways markets.'), findsOneWidget);
    await tester.tap(find.text(Strings.useThis).first);
    await wait(tester);
    expect(find.text(Strings.saveStrategy), findsNothing);
    expect(find.text(Strings.tries(['Fast average, bars: 10, 20, 30'])), findsOneWidget);
    await type(tester, 'Fast average, bars', '12');
    await type(tester, 'Share of the account to use (%)', '33.10');
    await type(tester, 'Stop loss (%)', '');
    await press(tester, Strings.checkRules);
    final checked = sent(server, '/preview', of: 1);
    expect(checked['kind'], 'TREND_FOLLOWING');
    final spec = (checked['spec'] as Map).cast<String, Object>();
    expect(readPath(spec, 'params.indicators.fast.period'), 12);
    expect(readPath(spec, 'params.allocation_pct'), '33.10');
    expect(hasPath(spec, 'risk.stop_loss_pct'), isFalse);
    expect(find.text('Buy when the average crosses.'), findsOneWidget);
    // Accepted, but it has no name yet.
    expect(find.text(Strings.nameToSave), findsOneWidget);
    await press(tester, Strings.saveStrategy);
    expect(server.calls('/v1/strategies').where((r) => r.method == 'POST'), isEmpty);
    await type(tester, Strings.name, 'Slow trend');
    await press(tester, Strings.saveStrategy);
    final created = sent(server, '/v1/strategies', of: 1);
    expect(created['name'], 'Slow trend');
    // What is saved is what the server read back, not what the phone put together.
    expect(created['spec'], jsonDecode(jsonEncode(trendSpec())));
    expect(sent(server, '/versions', of: 1)['spec'], created['spec']);
    expect(find.text(Strings.testOnPast), findsOneWidget);
  });

  testWidgets('a change after the check has to be checked again', (tester) async {
    await start(tester);
    await useTemplate(tester, 0);
    await type(tester, Strings.name, 'Slow trend');
    await press(tester, Strings.checkRules);
    expect(find.text(Strings.saveStrategy), findsOneWidget);
    await type(tester, 'Fast average, bars', '15');
    expect(find.text(Strings.saveStrategy), findsNothing);
    expect(find.text('Buy when the average crosses.'), findsNothing);
    expect(find.text(Strings.checkRules), findsOneWidget);
  });

  testWidgets('a figure out of range or of the wrong kind is refused on the phone', (tester) async {
    final server = await start(tester);
    await useTemplate(tester, 0);
    for (final (label, text, problem) in [
      ('Fast average, bars', '1', 'At least 2.'),
      ('Fast average, bars', '2.5', Strings.wholeNumber),
      ('Share of the account to use (%)', '100.01', 'At most 100.'),
      ('Share of the account to use (%)', '', Strings.enterValue),
      ('Stop loss (%)', '-3', Strings.aboveZero),
    ]) {
      final before = tester.widget<TextField>(field(label)).controller!.text;
      await type(tester, label, text);
      expect(find.text(problem), findsOneWidget, reason: '$label $text');
      await press(tester, Strings.checkRules);
      await type(tester, label, before);
    }
    expect(server.calls('/preview'), isEmpty);
  });

  testWidgets('rules in words are sent alone, and what was not understood is said', (tester) async {
    final server = await start(
      tester,
      prepare: (s) => s.answers['/v1/strategies/preview'] = (_) => previewJson(ignored: ['on a full moon']),
    );
    await press(tester, Strings.newStrategy);
    await press(tester, Strings.describeRules);
    await type(tester, Strings.theRules, 'Buy on a cross on a full moon ');
    await press(tester, Strings.checkRules);
    expect(sent(server, '/preview', of: 1), {'natural_language': 'Buy on a cross on a full moon'});
    expect(find.textContaining('on a full moon'), findsNWidgets(2));
    expect(find.textContaining(Strings.notUnderstood), findsOneWidget);
    expect(find.text(Strings.saveStrategy), findsOneWidget);
  });

  testWidgets('a new strategy says what it is for before its rules are checked (V3-08.01)', (tester) async {
    final server = await start(tester, prepare: (s) => s.answers['/v1/strategy-templates'] = (_) => withGoals);
    await useTemplate(tester, 0);
    // The objective starts at the one these rules serve; the market and the money are asked.
    expect(find.text('Follow a rise'), findsOneWidget);
    await press(tester, Strings.checkRules);
    expect(server.calls('/preview'), isEmpty);
    await press(tester, Strings.goalMarket);
    await press(tester, 'Indian shares');
    await type(tester, '${Strings.goalCapital} (INR)', '1,00,000');
    await type(tester, '${Strings.goalLoss} (INR)', '100001');
    expect(find.text(Strings.lossAboveMoney), findsOneWidget);
    await press(tester, Strings.checkRules);
    expect(server.calls('/preview'), isEmpty);
    await type(tester, '${Strings.goalLoss} (INR)', '5000');
    await press(tester, Strings.checkRules);
    expect(sent(server, '/preview', of: 1)['goal'], {
      'market': 'SHARES',
      'objective': 'FOLLOW_RISES',
      'capital': {'amount': '100000', 'currency': 'INR'},
      'max_loss': {'amount': '5000', 'currency': 'INR'},
    });
  });

  testWidgets('the goal starts from what a template says it is for, where its kind usually is for something else', (
    tester,
  ) async {
    final first = (templates['items']! as List<Object?>).first! as Map<String, Object?>;
    await start(
      tester,
      prepare: (s) => s.answers['/v1/strategy-templates'] = (_) => {
        ...withGoals,
        'items': [
          {...first, 'objective': 'OWN_RULES'},
        ],
        'objectives': [
          ...withGoals['objectives']! as List<Object?>,
          {
            'objective': 'OWN_RULES',
            'title': 'Something of my own',
            'description': 'Rules that follow none of these.',
            'kinds': ['TREND_FOLLOWING'],
          },
        ],
      },
    );
    await useTemplate(tester, 0);
    expect(find.text('Something of my own'), findsOneWidget);
    expect(find.text('Follow a rise'), findsNothing);
  });

  testWidgets('the goal is read from the words, and what is missing is asked for (V3-08.01)', (tester) async {
    await start(
      tester,
      prepare: (s) => s.answers.addAll({
        '/v1/strategy-templates': (_) => withGoals,
        '/v1/strategies/preview': (_) => {
          ...previewJson(),
          'cautions': ['Nothing in these rules sells a holding.'],
          'goal': {
            'market': 'CRYPTO',
            'objective': 'FOLLOW_RISES',
            'capital': {'amount': '500', 'currency': 'USDT'},
          },
        },
      }),
    );
    await press(tester, Strings.newStrategy);
    await press(tester, Strings.describeRules);
    await type(tester, Strings.theRules, 'Buy bitcoin with a budget of 500 usdt');
    await press(tester, Strings.checkRules);
    expect(find.text('Crypto coins'), findsOneWidget);
    expect(tester.widget<TextField>(field('${Strings.goalCapital} (USDT)')).controller!.text, '500');
    expect(find.textContaining('Nothing in these rules sells a holding.'), findsOneWidget);
    expect(find.text(Strings.goalMissing), findsOneWidget);
    expect(find.text(Strings.saveStrategy), findsNothing);
    // Other words are read anew: what the old ones said does not stay behind.
    await type(tester, Strings.theRules, 'Buy reliance');
    expect(find.text('Crypto coins'), findsNothing);
    expect(tester.widget<TextField>(field(Strings.goalCapital)).controller!.text, isEmpty);
  });

  testWidgets('money typed before the market is known is sent before saving (V3-08.01)', (tester) async {
    Map<String, dynamic> answer({bool whole = false}) => {
      ...previewJson(),
      'goal': {
        'market': 'SHARES',
        'objective': 'FOLLOW_RISES',
        if (whole) 'capital': {'amount': '9000', 'currency': 'INR'},
        if (whole) 'max_loss': {'amount': '500', 'currency': 'INR'},
      },
    };
    final server = await start(
      tester,
      prepare: (s) =>
          s.answers.addAll({'/v1/strategy-templates': (_) => withGoals, '/v1/strategies/preview': (_) => answer()}),
    );
    await press(tester, Strings.newStrategy);
    await press(tester, Strings.describeRules);
    await type(tester, Strings.theRules, 'Buy indian shares');
    await type(tester, Strings.goalCapital, '9000');
    await type(tester, Strings.goalLoss, '500');
    await press(tester, Strings.checkRules);
    // The money had no currency yet, so the server has not seen it.
    expect(find.text(Strings.goalMissing), findsOneWidget);
    expect(find.text(Strings.saveStrategy), findsNothing);
    server.answers['/v1/strategies/preview'] = (_) => answer(whole: true);
    await press(tester, Strings.checkRules);
    expect((sent(server, '/preview', of: 2)['goal'] as Map)['capital'], {'amount': '9000', 'currency': 'INR'});
    expect(find.text(Strings.saveStrategy), findsOneWidget);
  });

  testWidgets('rules the server refuses cannot be saved', (tester) async {
    await start(
      tester,
      prepare: (s) =>
          s.answers['/v1/strategies/preview'] = (_) => previewJson(issue: 'Nothing in the text says when to buy.'),
    );
    await press(tester, Strings.newStrategy);
    await press(tester, Strings.describeRules);
    await type(tester, Strings.theRules, 'make money fast');
    await press(tester, Strings.checkRules);
    expect(find.text(Strings.rulesUnusable), findsOneWidget);
    expect(find.text('Nothing in the text says when to buy.'), findsOneWidget);
    expect(find.text(Strings.saveStrategy), findsNothing);
  });

  testWidgets('fixed shares start empty and name real instruments', (tester) async {
    final server = await start(tester);
    await useTemplate(tester, 1);
    expect(find.text('ins_example_a'), findsNothing);
    await press(tester, Strings.checkRules);
    expect(server.calls('/preview'), isEmpty);
    await press(tester, 'RELIANCE');
    await type(tester, Strings.share, '1,0.5');
    await press(tester, Strings.checkRules);
    expect(readWeights((sent(server, '/preview', of: 1)['spec'] as Map).cast()), {relianceId: '10.5'});
  });

  testWidgets('a strategy whose first version was lost offers to save it', (tester) async {
    final server = await start(tester, strategy: strategyJson(saved: false));
    await press(tester, 'Slow trend');
    expect(find.text(Strings.testOnPast), findsNothing);
    await press(tester, Strings.saveFirstVersion);
    expect(sent(server, '/versions', of: 1)['spec'], jsonDecode(jsonEncode(trendSpec())));
    expect(find.text(Strings.testOnPast), findsOneWidget);
  });

  testWidgets('changed rules become a new version; only values these rules have are offered', (tester) async {
    final own = trendSpec();
    (own['params']! as Map).remove('allocation_pct');
    final server = await start(tester, strategy: strategyJson(spec: own));
    await press(tester, 'Slow trend');
    await press(tester, Strings.changeTheRules);
    expect(find.text(Strings.changeRulesNote), findsOneWidget);
    expect(field('Share of the account to use (%)'), findsNothing);
    expect(field('Fast average, bars'), findsOneWidget);
    await press(tester, Strings.checkRules);
    await press(tester, Strings.saveNewVersion);
    sent(server, '/versions', of: 1);
    expect(find.text(Strings.testsSoFar), findsOneWidget);
  });

  testWidgets('of several templates of one kind, the one the rules came from is offered', (tester) async {
    final own = jsonDecode(jsonEncode(trendSpec())) as Map<String, dynamic>;
    ((own['params'] as Map)['indicators'] as Map)['average'] = {'type': 'SMA', 'period': 50};
    final spec = own.cast<String, Object>();
    final first = templates['items']!.first;
    await start(
      tester,
      strategy: strategyJson(spec: spec),
      prepare: (s) => s.answers['/v1/strategy-templates'] = (_) => {
        'items': [
          first,
          {
            ...first,
            'template_id': 'second',
            'spec': spec,
            'parameters': [
              parameter('params.indicators.average.period', 'Average, bars', 'INTEGER', low: '2', high: '500'),
            ],
          },
        ],
      },
    );
    await press(tester, 'Slow trend');
    await press(tester, Strings.changeTheRules);
    expect(field('Average, bars'), findsOneWidget);
    expect(field('Fast average, bars'), findsNothing);
  });

  testWidgets('a reader sees strategies but is not offered to write or test', (tester) async {
    await start(
      tester,
      strategy: strategyJson(),
      prepare: (s) => (s.me['membership'] as Map)['roles'] = ['COMPLIANCE_OFFICER'],
    );
    expect(find.text(Strings.newStrategy), findsNothing);
    await press(tester, 'Slow trend');
    expect(find.text(Strings.testOnPast), findsNothing);
    expect(find.text(Strings.changeTheRules), findsNothing);
  });

  testWidgets('a test is started with the costs that fit the instrument, and then followed', (tester) async {
    final server = await start(tester, strategy: strategyJson());
    server.dropOnce.add('POST /v1/backtests');
    await press(tester, 'Slow trend');
    await press(tester, Strings.testOnPast);
    await press(tester, 'RELIANCE');
    expect(find.text('Indian equity, delivery'), findsOneWidget);
    expect(find.text('US shares'), findsNothing);
    await type(tester, Strings.startingMoneyIn('INR'), '2,50,000.50');
    await press(tester, Strings.runTest);
    await press(tester, Strings.runTest);
    final body = sent(server, '/v1/backtests', of: 2);
    expect(body['strategy_version_id'], versionId);
    expect(body['instrument_ids'], [relianceId]);
    expect(body['initial_capital'], {'amount': '250000.50', 'currency': 'INR'});
    expect(body['cost_model_version'], 'delivery-v1');
    expect(body['mode'], 'WALK_FORWARD');
    expect(body['walk_forward_folds'], 4);
    expect(body['holdout_from'], isNull);
    final today = DayRow.today();
    expect(DateTime.parse(body['to'] as String), today);
    expect(DateTime.parse(body['from'] as String), today.subtract(const Duration(days: 730)));
    final keys = {
      for (final call in server.calls('/v1/backtests'))
        if (call.method == 'POST') call.headers['Idempotency-Key'],
    };
    expect(keys, hasLength(1));
    expect(find.text(Strings.testWaiting), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('a single run has no steps, and held-back prices are not asked for twice', (tester) async {
    final server = await start(tester, strategy: strategyJson(heldFrom: '2026-06-01T00:00:00Z'));
    await press(tester, 'Slow trend');
    await press(tester, Strings.testOnPast);
    expect(find.text(Strings.holdBack), findsNothing);
    await press(tester, 'RELIANCE');
    await type(tester, Strings.steps, '1');
    expect(find.text(Strings.stepsWrong), findsOneWidget);
    await press(tester, Strings.walkForward);
    await press(tester, Strings.singleRun);
    expect(find.text(Strings.singleRunHint), findsOneWidget);
    await press(tester, Strings.runTest);
    final body = sent(server, '/v1/backtests', of: 1);
    expect(body['mode'], 'SINGLE');
    expect(body['walk_forward_folds'], isNull);
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('an instrument no cost model covers cannot be tested', (tester) async {
    final server = await start(
      tester,
      strategy: strategyJson(spec: weightsSpec({relianceId: '60'})),
      prepare: (s) => s.answers['/v1/cost-models'] = (_) => {
        'items': [costModel('us-v1', 'US shares', currency: 'USD')],
      },
    );
    await press(tester, 'Slow trend');
    await press(tester, Strings.testOnPast);
    // The rules name the instruments, so none is asked for.
    expect(find.text('RELIANCE'), findsOneWidget);
    expect(find.text(Strings.change), findsNothing);
    expect(find.text(Strings.noCostModel), findsOneWidget);
    await press(tester, Strings.runTest);
    expect(server.calls('/v1/backtests').where((r) => r.method == 'POST'), isEmpty);
  });
}
