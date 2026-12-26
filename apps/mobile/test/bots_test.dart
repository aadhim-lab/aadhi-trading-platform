// V3-25.12 and V3-04.03, client side: bots run on the server; the phone makes them inside an
// approved permission, shows what they did and why, and steers them. The service decides.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'strategies_test.dart' show inr, strategyJson, versionId;
import 'support/fakes.dart';

const botId = 'bot_01jg2m4t6y8a0c2e4g6j8m0p2r';
const botPath = '/v1/bots/$botId';
const practiceId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
const orderId = 'ord_01jg2m4t6y8a0c2e4g6j8m0p2r';

/// As the bots service answers, taken from a run of its own tests.
Map<String, dynamic> botJson({String state = 'RUNNING', String? reason, List<Map<String, dynamic>>? activity}) => {
  'bot_id': botId,
  'name': 'Practice bot',
  'account_id': practiceId,
  'kind': 'DCA',
  'strategy_version_id': versionId,
  'mandate_id': 'mnd_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'instrument_ids': [relianceId],
  'schedule': {'kind': 'MARKET_HOURS', 'interval_seconds': null, 'cron': null, 'timezone': 'Asia/Kolkata'},
  'parameters': {'capital': inr('100000'), 'tunable': <String, Object>{}},
  'state': state,
  'state_reason': reason,
  'last_heartbeat_at': null,
  'last_decision_at': null,
  'open_orders': 0,
  'realized_pnl': inr('-12.40'),
  'capital': inr('100000'),
  'cash': inr('85220.99'),
  'fees_paid': inr('4.91'),
  'holdings': [
    {
      'instrument_id': relianceId,
      'quantity': '142',
      'average_cost': inr('104.0775352112676056338028169014085'),
      'simulated': true,
    },
  ],
  'next_run_at': state == 'RUNNING' ? '2026-12-23T10:15:15Z' : null,
  'recent_activity': activity,
  'created_at': '2026-12-23T09:00:00Z',
  'mode': 'PAPER',
  'simulated': true,
};

Map<String, dynamic> pass(String outcome, String summary, {bool alert = false, List<String> orders = const []}) => {
  'at': '2026-12-23T10:15:00Z',
  'bar_at': null,
  'outcome': outcome,
  'summary': summary,
  'order_ids': orders,
  'alert': alert,
  'simulated': true,
};

void main() {
  Future<FakeServer> open(
    WidgetTester tester, {
    List<String> roles = const ['RETAIL_TRADER'],
    void Function(FakeServer)? arrange,
  }) async {
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final server = t.server;
    server.me['membership'] = {...server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    server.answers['GET /v1/bots'] = (_) => {
      'items': [botJson()],
      'next_cursor': null,
    };
    server.answers['GET $botPath'] = (_) => botJson(activity: [pass('NO_ACTION', 'No rule asked for an order.')]);
    server.answers['/v1/strategy-versions/$versionId'] = (_) {
      final strategy = strategyJson();
      return {
        'strategy_id': strategy['strategy_id'],
        'name': strategy['name'],
        'kind': strategy['kind'],
        'status': strategy['status'],
        'version': (strategy['versions'] as List).single,
      };
    };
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

  Map<String, dynamic> approvedMandate({String expires = '2099-01-01T00:00:00Z', String status = 'APPROVED'}) {
    final mandate = mandateJson();
    return {
      ...mandate,
      'status': status,
      'terms': {...mandate['terms'] as Map<String, dynamic>, 'expires_at': expires},
    };
  }

  List<http.Request> posts(FakeServer server, String path) => [
    for (final r in server.calls(path))
      if (r.method == 'POST') r,
  ];

  testWidgets('V3-14.05: the line about figures not for sharing is with the money of a bot', (tester) async {
    const line = 'Contains figures derived from CoinDCX prices. Not for sharing.';
    await open(
      tester,
      arrange: (s) {
        final bot = {...botJson(), 'sharing_notice': line};
        s.answers['GET /v1/bots'] = (_) => {
          'items': [bot],
        };
        s.answers['GET $botPath'] = (_) => bot;
      },
    );
    await tester.tap(find.text('Practice bot'));
    await settle(tester);
    expect(find.text(line), findsOneWidget);
  });

  testWidgets('V3-25.12: every bot is reachable, however many the account has', (tester) async {
    Map<String, dynamic> named(int at) => {...botJson(), 'bot_id': 'bot_$at', 'name': 'Bot number $at'};
    final server = await open(
      tester,
      arrange: (s) => s.answers['GET /v1/bots'] = (query) {
        final from = int.parse(query['cursor'] ?? '0');
        final to = from + 100;
        return {
          'items': [for (var at = from; at < to && at < 230; at++) named(at)],
          'next_cursor': to < 230 ? '$to' : null,
        };
      },
    );
    expect(find.text('Bot number 0'), findsOneWidget);
    expect(find.text('Bot number 229', skipOffstage: false), findsNothing);
    for (var press = 0; press < 4; press++) {
      await tester.ensureVisible(find.text(Strings.loadMore, skipOffstage: false));
      await tap(tester, find.text(Strings.loadMore));
    }
    expect(find.text('Bot number 229', skipOffstage: false), findsOneWidget);
    expect(find.text(Strings.loadMore, skipOffstage: false), findsNothing);
    expect(server.calls('/v1/bots'), hasLength(3));
  });

  testWidgets('V3-25.12: a bot shows its state, its own money after costs, and what it did and why', (tester) async {
    await open(
      tester,
      arrange: (server) => server.answers['GET $botPath'] = (_) => botJson(
        activity: [
          pass('ORDERED', 'Placed 1 order.', orders: [orderId]),
          pass('SKIPPED', 'Prices are too old to act on.', alert: true),
        ],
      ),
    );
    expect(find.text('Running'), findsOneWidget);
    await tap(tester, find.text('Practice bot'));
    expect(find.text('100000 INR'), findsOneWidget);
    expect(find.text('85220.99 INR'), findsOneWidget);
    expect(find.text('\u221212.40 INR'), findsOneWidget);
    expect(find.text('4.91 INR'), findsOneWidget);
    // An average that never ends is rounded, and says so.
    expect(find.text('142 at about 104.0775 INR each'), findsOneWidget);
    expect(find.text('Placed 1 order.'), findsOneWidget);
    expect(find.text(Strings.seeTheOrder), findsOneWidget);
    expect(find.text(Strings.needsAttention('Prices are too old to act on.')), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsNWidgets(3));
    expect(find.byType(SimulatedBanner), findsOneWidget);
  });

  for (final (state, offered) in [
    ('STOPPED', [Strings.startBot]),
    ('RUNNING', [Strings.pauseBot, Strings.stopBot]),
    ('PAUSED', [Strings.resumeBot, Strings.stopBot]),
    ('HALTED', [Strings.resumeBot, Strings.stopBot]),
    ('ERROR', [Strings.startBot, Strings.stopBot]),
  ]) {
    testWidgets('V3-04.03: a $state bot offers $offered', (tester) async {
      await open(tester, arrange: (server) => server.answers['GET $botPath'] = (_) => botJson(state: state));
      await tap(tester, find.text('Practice bot'));
      for (final label in [Strings.startBot, Strings.pauseBot, Strings.resumeBot, Strings.stopBot]) {
        expect(find.text(label), offered.contains(label) ? findsOneWidget : findsNothing, reason: label);
      }
    });
  }

  testWidgets('V3-25.12: stopping asks the server and shows the state the server gives', (tester) async {
    var state = 'RUNNING';
    final server = await open(
      tester,
      arrange: (server) {
        server.answers['GET $botPath'] = (_) => botJson(state: state, reason: 'As the server says.');
        server.answers['POST $botPath/stop'] = (_) {
          state = 'STOPPED';
          return botJson(state: state);
        };
      },
    );
    await tap(tester, find.text('Practice bot'));
    await tap(tester, find.text(Strings.stopBot));
    expect(posts(server, '$botPath/stop'), hasLength(1));
    expect(find.text('Stopped'), findsOneWidget);
    expect(find.text('As the server says.'), findsOneWidget);
    expect(find.text(Strings.startBot), findsOneWidget);
  });

  testWidgets('without an answer a stop is not claimed, and trying again repeats the same request', (tester) async {
    final server = await open(
      tester,
      arrange: (server) => server.answers['POST $botPath/stop'] = (_) => botJson(state: 'STOPPED'),
    );
    await tap(tester, find.text('Practice bot'));
    server.dropOnce.add('POST $botPath/stop');
    await tap(tester, find.text(Strings.stopBot));
    expect(find.text('Running'), findsOneWidget);
    expect(find.text('Stopped'), findsNothing);
    await tap(tester, find.text(Strings.stopBot));
    expect({for (final r in posts(server, '$botPath/stop')) r.headers['idempotency-key']}, hasLength(1));
  });

  testWidgets('the open bot is read again every 15 seconds', (tester) async {
    final server = await open(tester);
    await tap(tester, find.text('Practice bot'));
    final before = server.calls(botPath).length;
    server.answers['GET $botPath'] = (_) => botJson(state: 'HALTED', reason: 'Trading is halted for this account.');
    await tester.pump(const Duration(seconds: 15));
    await settle(tester);
    expect(server.calls(botPath).length, before + 1);
    expect(find.text('Halted'), findsOneWidget);
    expect(find.text('Trading is halted for this account.'), findsOneWidget);
  });

  testWidgets('V3-13.07: a bot is made exactly inside its approved permission, and is not started', (tester) async {
    final server = await open(
      tester,
      arrange: (server) {
        server.mandates = [
          approvedMandate(status: 'PROPOSED'),
          approvedMandate(expires: '2020-01-01T00:00:00Z'),
          approvedMandate(),
        ];
        server.answers['POST /v1/bots'] = (_) => botJson(state: 'STOPPED');
        server.answers['GET $botPath'] = (_) => botJson(state: 'STOPPED');
        for (final path in ['/v1/backtests', '/v1/research/evaluations']) {
          server.answers[path] = (_) => {'items': <Object>[], 'simulated': true};
        }
      },
    );
    await tap(tester, find.text(Strings.newBot));
    await tap(tester, find.text(Strings.botPermission));
    // Only the approved permission that has not ended is offered.
    await tap(tester, find.text('Slow trend · Version 2').last);
    // What supports these rules is shown before anything is made from them.
    expect(find.text(Strings.noEvidence(2)), findsOneWidget);
    expect(find.text(Strings.noStopLoss), findsOneWidget);
    final create = find.widgetWithText(FilledButton, Strings.makeBot);
    await tester.enterText(find.widgetWithText(TextField, Strings.name), ' Morning buyer ');
    final capital = find.widgetWithText(TextField, '${Strings.capital} (INR)');
    await tester.enterText(capital, '25000.01');
    await tester.pump();
    expect(find.text(Strings.capitalWithinPermission), findsOneWidget);
    expect(tester.widget<FilledButton>(create).onPressed, isNull);
    await tester.enterText(capital, '12,500.50');
    await tester.pump();
    await tap(tester, create);

    final sent = jsonDecode(posts(server, '/v1/bots').single.body) as Map<String, dynamic>;
    expect(sent['name'], 'Morning buyer');
    expect(sent['account_id'], practiceId);
    expect(sent['mandate_id'], 'mnd_01jg2m4t6y8a0c2e4g6j8m0p2r');
    expect(sent['strategy_version_id'], versionId);
    expect(sent['instrument_ids'], [relianceId]);
    expect((sent['schedule'] as Map)['kind'], 'MARKET_HOURS');
    expect(sent['parameters'], {
      'capital': {'amount': '12500.50', 'currency': 'INR'},
    });
    expect(posts(server, '/start'), isEmpty);
    expect(find.text('Stopped'), findsOneWidget);
    expect(find.text(Strings.startBot), findsOneWidget);
  });

  testWidgets('V3-13.07: without an approved permission there is nothing to make a bot from', (tester) async {
    await open(tester, arrange: (server) => server.mandates = [approvedMandate(status: 'PROPOSED')]);
    await tap(tester, find.text(Strings.newBot));
    expect(find.text(Strings.noPermissionYet), findsOneWidget);
    expect(find.text(Strings.newBotPermission), findsOneWidget);
    expect(tester.widget<FilledButton>(find.widgetWithText(FilledButton, Strings.makeBot)).onPressed, isNull);
  });

  testWidgets('a role that cannot trade can look at a bot but not steer it', (tester) async {
    await open(tester, roles: ['RISK_OFFICER']);
    expect(find.text(Strings.newBot), findsNothing);
    await tap(tester, find.text('Practice bot'));
    expect(find.text('Running'), findsOneWidget);
    expect(find.text(Strings.stopBot), findsNothing);
    expect(find.text(Strings.pauseBot), findsNothing);
  });
}
