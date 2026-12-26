// V3-08.07, client side: a strategy version is approved or rejected once, on what it says now, and
// a person's review of their own work is never shown as an independent one.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'bots_test.dart' show botJson, botPath;
import 'strategies_test.dart' show strategyId, strategyJson, strategyPath, versionId;
import 'support/fakes.dart';

const versionPath = '/v1/strategy-versions/$versionId';
const decisionPath = '$versionPath/decision';
const meId = 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r';
const someoneElse = 'usr_01jg2m4t6y8a0c2e4g6j8m0p9z';

/// A decision by the signed-in person.
Map<String, dynamic> reviewJson({String status = 'APPROVED', bool independent = true, String? hash}) => {
  'status': status,
  'spec_hash': hash ?? 'a' * 64,
  'decided_by': meId,
  'decided_at': '2026-12-24T05:00:00Z',
  'independent': independent,
  'note': 'Read the rules and the test.',
};

void main() {
  late Map<String, dynamic>? review;
  late String author;
  late String status;

  setUp(() {
    review = null;
    author = meId;
    status = 'DRAFT';
  });

  Map<String, dynamic> strategy() {
    final json = strategyJson(status: status);
    return {
      ...json,
      'versions': [
        {
          ...(json['versions'] as List).single as Map<String, dynamic>,
          'created_by': author,
          'spec': {
            'kind': 'TREND_FOLLOWING',
            'risk': {'stop_loss_pct': '5'},
          },
          'review': review,
        },
      ],
      'current_version_id': review?['status'] == 'APPROVED' ? versionId : null,
    };
  }

  Future<FakeServer> start(WidgetTester tester, {List<String> roles = const ['RETAIL_TRADER']}) async {
    tester.view.physicalSize = const Size(400, 3600);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final server = t.server;
    server.me['membership'] = {...server.me['membership'] as Map<String, dynamic>, 'roles': roles};
    server.answers.addAll({
      '/v1/strategies': (_) => {
        'items': [strategy()],
      },
      strategyPath: (_) => strategy(),
      versionPath: (_) => {
        'strategy_id': strategyId,
        'name': 'Slow trend',
        'kind': 'TREND_FOLLOWING',
        'status': status,
        'version': (strategy()['versions'] as List).single,
        'summary': 'Buy on a cross, sell on the way back.',
        'code': 'class TrendFollowing:',
      },
      'POST $decisionPath': (_) {
        final sent = jsonDecode(server.calls(decisionPath).last.body) as Map<String, dynamic>;
        review = reviewJson(
          status: sent['decision'] == 'APPROVE' ? 'APPROVED' : 'REJECTED',
          independent: author != meId,
        );
        return strategy();
      },
      for (final path in ['/v1/backtests', '/v1/research/evaluations'])
        path: (_) => {'items': <Object>[], 'simulated': true},
      'GET /v1/bots': (_) => {
        'items': [botJson(state: 'STOPPED')],
      },
      'GET $botPath': (_) => botJson(state: 'STOPPED'),
    });
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  Future<void> openStrategy(WidgetTester tester) async {
    await openSection(tester, Strings.strategies);
    await tap(tester, find.text('Slow trend'));
  }

  testWidgets('alone, a person approves their own version and it is called their own review', (tester) async {
    final server = await start(tester);
    await openStrategy(tester);
    expect(find.text(Strings.versionUndecided), findsOneWidget);
    await tap(tester, find.text(Strings.reviewVersion(2)));
    // The version's own words, not those of a draft that may have changed since.
    expect(find.text('Buy on a cross, sell on the way back.'), findsOneWidget);
    expect(find.text(Strings.noEvidence(2)), findsOneWidget);
    expect(find.text(Strings.reviewingOwn), findsOneWidget);
    await tap(tester, find.text(Strings.savedRules));
    expect(find.text('risk.stop_loss_pct'), findsOneWidget);
    expect(find.text('class TrendFollowing:'), findsNothing);
    await tap(tester, find.text(Strings.rulesAsCode));
    expect(find.text('class TrendFollowing:'), findsOneWidget);
    await tester.enterText(find.widgetWithText(TextField, Strings.reviewNote), ' Looks right. ');
    await tap(tester, find.text(Strings.approveVersion(2)));

    expect(jsonDecode(server.calls(decisionPath).single.body), {
      'spec_hash': 'a' * 64,
      'decision': 'APPROVE',
      'note': 'Looks right.',
    });
    expect(find.text(Strings.versionInForce), findsOneWidget);
    expect(find.text(Strings.ownReview), findsOneWidget);
    expect(find.text(Strings.reviewedByYou), findsNothing);
    expect(find.text(Strings.reviewedBySecond), findsNothing);
    expect(find.text(Strings.reviewVersion(2)), findsNothing);
  });

  testWidgets('in an organisation the author cannot review, and reads who can', (tester) async {
    await start(tester, roles: ['TENANT_ADMIN']);
    await openStrategy(tester);
    expect(find.text(Strings.reviewVersion(2)), findsNothing);
    expect(find.text(Strings.secondPersonApproves), findsOneWidget);
  });

  testWidgets('a colleague without the reviewing role is not offered it', (tester) async {
    author = someoneElse;
    await start(tester, roles: ['RESEARCHER']);
    await openStrategy(tester);
    expect(find.text(Strings.reviewVersion(2)), findsNothing);
    expect(find.text(Strings.secondPersonApproves), findsOneWidget);
  });

  testWidgets('a risk officer rejects a colleague’s version', (tester) async {
    author = someoneElse;
    final server = await start(tester, roles: ['RISK_OFFICER']);
    await openStrategy(tester);
    await tap(tester, find.text(Strings.reviewVersion(2)));
    expect(find.text(Strings.reviewingOwn), findsNothing);
    await tap(tester, find.text(Strings.reject));
    expect(jsonDecode(server.calls(decisionPath).single.body)['decision'], 'REJECT');
    expect(find.text(Strings.versionRejected), findsOneWidget);
    expect(find.text(Strings.reviewedByYou), findsOneWidget);
  });

  testWidgets('without an answer nothing is claimed, and trying again repeats the same request', (tester) async {
    final server = await start(tester);
    await openStrategy(tester);
    await tap(tester, find.text(Strings.reviewVersion(2)));
    server.offline = true;
    await tap(tester, find.text(Strings.approveVersion(2)));
    expect(find.text('Cannot reach the server'), findsWidgets);
    expect(find.text(Strings.approval), findsOneWidget);
    server.offline = false;
    await tap(tester, find.text(Strings.approveVersion(2)));
    expect(find.text(Strings.versionInForce), findsOneWidget);
    expect({for (final r in server.calls(decisionPath)) r.headers['Idempotency-Key']}, hasLength(1));
  });

  testWidgets('a suspended strategy offers no review', (tester) async {
    status = 'SUSPENDED';
    await start(tester);
    await openStrategy(tester);
    expect(find.text(Strings.suspendedNoApproval), findsOneWidget);
    expect(find.text(Strings.reviewVersion(2)), findsNothing);
  });

  testWidgets('a bot says when nobody approved its version, and leads to where that is done', (tester) async {
    await start(tester);
    await openSection(tester, Strings.bots);
    await tap(tester, find.text(botJson()['name'] as String));
    expect(find.text(Strings.versionNotApproved), findsOneWidget);
    final startButton = find.widgetWithText(FilledButton, Strings.startBot);
    expect(tester.widget<FilledButton>(startButton).onPressed, isNull);
    await tap(tester, find.text(Strings.goToApproval));
    await tap(tester, find.text(Strings.reviewVersion(2)));
    await tap(tester, find.text(Strings.approveVersion(2)));
    await tester.pageBack();
    await settle(tester);
    expect(tester.widget<FilledButton>(startButton).onPressed, isNotNull);
    expect(find.text(Strings.versionNotApproved), findsNothing);
  });

  testWidgets('an approval given for other rules does not count', (tester) async {
    review = reviewJson(hash: 'c' * 64);
    await start(tester);
    await openSection(tester, Strings.bots);
    await tap(tester, find.text(botJson()['name'] as String));
    expect(find.text(Strings.versionNotApproved), findsOneWidget);
  });

  testWidgets('the author’s own review is not passed off as a second person’s to a colleague', (tester) async {
    author = someoneElse;
    // Even if the record claimed otherwise.
    review = {...reviewJson(), 'decided_by': someoneElse};
    await start(tester, roles: ['RISK_OFFICER']);
    await openStrategy(tester);
    expect(find.text(Strings.authorsReview), findsOneWidget);
    expect(find.text(Strings.reviewedBySecond), findsNothing);
  });

  testWidgets('an earlier approved version can be put in force again', (tester) async {
    review = reviewJson(independent: false);
    const newerId = 'stv_01jg2m4t6y8a0c2e4g6j8m0p3x';
    var current = newerId;
    final server = await start(tester);
    server.answers[strategyPath] = (_) {
      final json = strategy();
      final older = (json['versions'] as List).single as Map<String, dynamic>;
      return {
        ...json,
        'versions': [
          older,
          {...older, 'strategy_version_id': newerId, 'version': 3},
        ],
        'current_version_id': current,
      };
    };
    server.answers['POST $strategyPath/rollback'] = (_) {
      current = versionId;
      return strategy();
    };
    await openStrategy(tester);
    expect(find.text(Strings.useVersion(3)), findsNothing);
    await tap(tester, find.text(Strings.useVersion(2)));
    expect(jsonDecode(server.calls('$strategyPath/rollback').single.body), {
      'strategy_version_id': versionId,
      'spec_hash': 'a' * 64,
    });
    expect(find.text(Strings.useVersion(2)), findsNothing);
    expect(find.text(Strings.useVersion(3)), findsOneWidget);
  });

  testWidgets('whoever saved the same rules earlier is an author too', (tester) async {
    author = someoneElse;
    final server = await start(tester, roles: ['RISK_OFFICER']);
    server.answers[strategyPath] = (_) {
      final json = strategy();
      final version = (json['versions'] as List).single as Map<String, dynamic>;
      return {
        ...json,
        'versions': [
          {...version, 'strategy_version_id': 'stv_01jg2m4t6y8a0c2e4g6j8m0p1a', 'version': 1, 'created_by': meId},
          version,
        ],
      };
    };
    await openStrategy(tester);
    expect(find.text(Strings.reviewVersion(2)), findsNothing);
    expect(find.text(Strings.secondPersonApproves), findsNWidgets(2));
  });
}
