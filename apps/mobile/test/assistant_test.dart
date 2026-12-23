// V3-06.06 and V3-09.10, client side: every statement of the assistant is shown with the records
// behind it, one without a record is marked unverified, and what is missing is said.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

Map<String, dynamic> agentJson(String id, String subject) => {
  'agent_id': id,
  'version': '1',
  'purpose': 'Purpose of $id.',
  'subject': subject,
  'reads': ['getAccount'],
  'statement_kinds': ['FACT'],
  'data_classification': 'CONFIDENTIAL',
  'timeout_seconds': 20,
  'max_input_tokens': 8000,
  'max_output_tokens': 1000,
  'can_change_state': false,
};

Map<String, dynamic> agentsJson({bool model = false}) => {
  'status': {
    'provider': model ? 'EXTERNAL' : 'RULES',
    'model': model ? 'model-x' : 'rules-v1',
    'external_calls_enabled': model,
    'reason': 'No outside model.',
    'monthly_budget': null,
  },
  'items': [
    agentJson('ORCHESTRATOR', 'ACCOUNT'),
    agentJson('PRODUCT_SPECIALIST', 'INSTRUMENT'),
    agentJson('RISK_ASSISTANT', 'ACCOUNT'),
    agentJson('SUPPORT_EXPLAINER', 'DECISION'),
  ],
};

Map<String, dynamic> said(
  String text, {
  String kind = 'FACT',
  List<String> from = const ['S1'],
  String? basis,
  String? next,
}) => {
  'kind': kind,
  'text': text,
  'basis': basis ?? (from.isEmpty ? 'UNSOURCED' : 'SOURCED'),
  'source_ids': from,
  'candidate_id': null,
  'suggested_agent': next,
};

Map<String, dynamic> runJson(
  String agent,
  List<Map<String, dynamic>> statements, {
  String status = 'COMPLETED',
  String? detail,
  String link = '/v1/accounts/acc_1',
  List<Map<String, dynamic>> withheld = const [],
  List<Map<String, dynamic>> absences = const [],
  bool injection = false,
}) => {
  'run_id': 'run_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'agent_id': agent,
  'agent_version': '1',
  'status': status,
  'status_detail': detail,
  'account_id': null,
  'decision_id': null,
  'instrument_id': null,
  'question': null,
  'statements': statements,
  'sources': [
    {
      'source_id': 'S1',
      'operation': 'getAccount',
      'title': 'The first record',
      'link': link,
      'record_sha256': 'a' * 64,
      'fetched_at': '2026-12-23T10:00:00Z',
      'fields': [
        {'name': 'base_currency', 'value': 'INR'},
      ],
      'text_withheld': false,
    },
  ],
  'withheld': withheld,
  'absences': absences,
  'injection_suspected': injection,
  'provider': 'RULES',
  'model': 'rules-v1',
  'usage': {'input_tokens': 0, 'output_tokens': 0, 'cost': null},
  'trace': {
    'trace_id': 't',
    'prompt_sha256': 'b' * 64,
    'output_sha256': null,
    'latency_ms': 3,
    'provider_request_id': null,
  },
  'requested_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'created_at': '2026-12-23T10:00:00Z',
  'notice': 'It is not advice and it places no order.',
  'simulated': true,
};

void main() {
  const runs = 'POST /v1/assistant/runs';

  Future<FakeServer> start(
    WidgetTester tester,
    Map<String, dynamic> Function() answer, {
    bool model = false,
    void Function(FakeServer)? arrange,
  }) async {
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.answers['/v1/assistant/agents'] = (_) => agentsJson(model: model);
    t.server.answers[runs] = (_) => answer();
    arrange?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  final ask = find.widgetWithText(FilledButton, Strings.assistantAsk);

  Map<String, dynamic> sent(FakeServer server) =>
      jsonDecode(server.calls('/v1/assistant/runs').last.body) as Map<String, dynamic>;

  testWidgets('V3-06.06: a statement without a record behind it is marked unverified', (tester) async {
    await start(
      tester,
      () => runJson('ORCHESTRATOR', [
        said('The account is named Practice.'),
        said('Markets were calm.', from: []),
        // Called sourced, but the record it names is not in the answer.
        said('This cites nothing the reader can open.', from: ['S9'], basis: 'SOURCED'),
      ]),
    );
    await openSection(tester, Strings.assistant);
    expect(find.text(Strings.assistantRules), findsOneWidget);
    expect(find.text(Strings.assistantQuestion), findsNothing);
    await tap(tester, ask);
    expect(find.text('From S1'), findsOneWidget);
    expect(find.text(Strings.unverified), findsNWidgets(2));
    expect(find.text('Fact'), findsOneWidget);
    expect(find.text(Strings.unverifiedDetail), findsNWidgets(2));
    expect(find.text('It is not advice and it places no order.'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsOneWidget);
    await tap(tester, find.text('S1 · The first record'));
    expect(find.text('Base currency'), findsOneWidget);
    expect(find.text('/v1/accounts/acc_1'), findsOneWidget);
    expect(find.text(Strings.assistantOpenRecord), findsNothing);
  });

  testWidgets('what was withheld, not read or suspicious is said', (tester) async {
    await start(
      tester,
      () => runJson(
        'ORCHESTRATOR',
        [said('One thing.')],
        withheld: [
          {'reason': 'UNSOURCED_NUMBER', 'count': 2},
        ],
        absences: [
          {'operation': 'listHalts', 'reason': 'NOT_YET_AVAILABLE'},
        ],
        injection: true,
      ),
    );
    await openSection(tester, Strings.assistant);
    await tap(tester, ask);
    expect(find.text('2 statements are not shown: gave a figure that is not in the records.'), findsOneWidget);
    expect(find.text('Not read, so nothing is said about it: the stops. Not available yet.'), findsOneWidget);
    expect(find.text(Strings.assistantInjection), findsOneWidget);
  });

  testWidgets('a run the model could not answer says so and shows no statement', (tester) async {
    await start(tester, () => runJson('ORCHESTRATOR', [], status: 'TIMED_OUT', detail: 'Not in time.'));
    await openSection(tester, Strings.assistant);
    await tap(tester, ask);
    expect(find.text('There is no answer: the model took too long. Not in time.'), findsOneWidget);
    expect(find.text(Strings.assistantNoStatements), findsNothing);
  });

  testWidgets('a next step asks the other helper about the same account', (tester) async {
    var agent = 'ORCHESTRATOR';
    final server = await start(
      tester,
      () => runJson(agent, [said('Ask about risk.', kind: 'PLAN_STEP', next: 'RISK_ASSISTANT')]),
    );
    await openSection(tester, Strings.assistant);
    await tap(tester, ask);
    final first = sent(server);
    agent = 'RISK_ASSISTANT';
    await tap(tester, find.text('Ask: Risk on this account').first);
    expect(first['agent_id'], 'ORCHESTRATOR');
    expect(sent(server)['agent_id'], 'RISK_ASSISTANT');
    expect(sent(server)['account_id'], first['account_id']);
    expect(first['account_id'], isNotNull);
  });

  testWidgets('a lost answer leaves no old one standing, and asking again repeats the same request', (tester) async {
    final server = await start(tester, () => runJson('ORCHESTRATOR', [said('One thing.')]));
    await openSection(tester, Strings.assistant);
    await tap(tester, ask);
    expect(find.text('One thing.'), findsOneWidget);
    server.dropOnce.add(runs);
    await tap(tester, ask);
    expect(find.text('One thing.'), findsNothing);
    await tap(tester, ask);
    expect(find.text('One thing.'), findsOneWidget);
    final keys = [for (final call in server.calls('/v1/assistant/runs')) call.headers['idempotency-key']];
    expect(keys[1], keys.last);
    expect(keys.first, isNot(keys.last));
  });

  testWidgets('with an outside model connected it says so and takes a question', (tester) async {
    final server = await start(tester, () => runJson('ORCHESTRATOR', [said('One thing.')]), model: true);
    await openSection(tester, Strings.assistant);
    expect(find.text(Strings.assistantModel('model-x')), findsOneWidget);
    await tester.enterText(find.byType(TextField), '  Is anything wrong?  ');
    await tap(tester, ask);
    expect(sent(server)['question'], 'Is anything wrong?');
  });

  testWidgets('V3-09.10: a decision is explained from its record, which opens from the answer', (tester) async {
    final server = await start(
      tester,
      () => runJson('SUPPORT_EXPLAINER', [said('It was refused.')], link: '/v1/decisions/dec_7/timeline'),
      arrange: (s) => s.orders = [
        orderJson(state: 'RISK_REJECTED', reasons: ['RISK_LIMIT']),
      ],
    );
    await openSection(tester, Strings.trade);
    await tap(tester, find.text('Buy 10 RELIANCE'));
    await tap(tester, find.text(Strings.openDecision));
    await tap(tester, find.text(Strings.assistantExplain));
    await tap(tester, ask);
    expect(sent(server)['decision_id'], startsWith('dec_'));
    expect(sent(server)['account_id'], isNull);
    expect(find.text('It was refused.'), findsOneWidget);
    await tap(tester, find.text('S1 · The first record'));
    await tap(tester, find.text(Strings.assistantOpenRecord));
    expect(find.text(Strings.whatHappened), findsOneWidget);
    expect(server.calls('/v1/decisions/dec_7/timeline'), isNotEmpty);
  });

  testWidgets('an instrument is chosen first, and only its helper is asked', (tester) async {
    final server = await start(tester, () => runJson('PRODUCT_SPECIALIST', [said('It is a share.')]));
    await openSection(tester, Strings.assistant);
    await tap(tester, find.text(Strings.assistantInstrument));
    expect(ask, findsNothing);
    await tap(tester, find.textContaining('RELIANCE').first);
    await tap(tester, ask);
    expect(sent(server)['agent_id'], 'PRODUCT_SPECIALIST');
    expect(sent(server)['instrument_id'], isNotNull);
    expect(find.text('It is a share.'), findsOneWidget);
  });
}
