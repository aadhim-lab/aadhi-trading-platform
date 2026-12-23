// V3-01.09 and V3-04.09, client side: administering a workspace from the phone. The control
// service decides; the app asks for a fresh code when it wants one and never doubles a change.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/form_parts.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const ravi = 'usr_01jg2m4t6y8a0c2e4g6j8m0p9z';
const paperId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
const member = '/v1/members/$ravi';

Map<String, dynamic> memberJson({
  String id = ravi,
  String name = 'Ravi Iyer',
  List<String> roles = const ['TRADER_OPERATOR'],
  List<String> accounts = const [],
  bool mfa = true,
}) => {
  'user': {'user_id': id, 'display_name': name, 'email': 'ravi@example.test', 'mfa_enrolled': mfa},
  'roles': roles,
  'account_ids': accounts,
  'joined_at': '2026-12-20T09:30:00Z',
};

Map<String, dynamic> invitationJson({String status = 'PENDING'}) => {
  'invitation_id': 'inv_1',
  'email': 'new.person@example.test',
  'roles': ['RESEARCHER'],
  'status': status,
  'created_at': '2026-12-22T09:30:00Z',
  'expires_at': '2026-12-29T09:30:00Z',
};

void main() {
  Future<FakeServer> start(
    WidgetTester tester, {
    String section = Strings.people,
    List<String> roles = const ['TENANT_ADMIN'],
    String kind = 'ORGANIZATION',
    List<Map<String, dynamic>>? members,
    void Function(FakeServer server)? prepare,
  }) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final me = t.server.me;
    (me['membership'] as Map)['roles'] = roles;
    (me['tenant'] as Map)['kind'] = kind;
    final own = memberJson(id: (me['user'] as Map)['user_id'] as String, name: 'Asha Rao', roles: roles);
    t.server.answers.addAll({
      '/v1/members': (_) => {
        'items': [
          own,
          ...(members ?? [memberJson()]),
        ],
      },
      '/v1/invitations': (_) => {
        'items': [invitationJson()],
      },
    });
    prepare?.call(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    if (section.isEmpty) {
      await tester.tap(find.widgetWithText(NavigationDestination, Strings.more));
      await settle(tester);
    } else {
      await openSection(tester, section);
    }
    return t.server;
  }

  List<http.Request> changes(FakeServer server, String method, String path) => [
    for (final call in server.calls(path))
      if (call.method == method) call,
  ];

  Future<void> press(WidgetTester tester, String label) async {
    await tester.tap(find.text(label).last);
    await settle(tester);
  }

  Future<void> confirm(WidgetTester tester, String code) async {
    await tester.enterText(find.widgetWithText(TextField, Strings.code), code);
    await tester.pump();
    await press(tester, Strings.confirmAndContinue);
  }

  testWidgets('people and audit are listed only for the roles that may open them', (tester) async {
    await start(tester, section: '', roles: ['RISK_OFFICER']);
    expect(find.text(Strings.audit), findsOneWidget);
    expect(find.text(Strings.people), findsNothing);
  });

  testWidgets('a trader sees neither', (tester) async {
    await start(tester, section: '', roles: ['TRADER_OPERATOR']);
    expect(find.text(Strings.settings), findsOneWidget);
    expect(find.text(Strings.audit), findsNothing);
    expect(find.text(Strings.people), findsNothing);
  });

  testWidgets('nobody is offered to change themselves, or a role only the operator gives', (tester) async {
    await start(
      tester,
      members: [
        memberJson(roles: ['STRATEGY_PUBLISHER'], mfa: false),
      ],
    );
    expect(find.text(Strings.you), findsOneWidget);
    expect(find.text(Strings.twoStepOff), findsOneWidget);
    expect(find.text(Strings.operatorRole), findsOneWidget);
    expect(find.text(Strings.changeRoles), findsNothing);
    expect(find.text(Strings.accounts), findsNothing);
    expect(find.text(Strings.remove), findsOneWidget);
  });

  testWidgets('a personal workspace offers no changes the server would refuse', (tester) async {
    await start(tester, kind: 'INDIVIDUAL', members: []);
    expect(find.text(Strings.personalWorkspace), findsOneWidget);
    expect(find.text('Asha Rao'), findsOneWidget);
    expect(find.text(Strings.inviteSomeone), findsNothing);
    expect(find.text(Strings.invitations), findsNothing);
  });

  testWidgets('new roles need a fresh code; a wrong one changes nothing and signs nobody out', (tester) async {
    final server = await start(
      tester,
      prepare: (s) {
        s.needsCode.add('PUT $member/roles');
        s.answers['$member/roles'] = (_) => memberJson(roles: ['RESEARCHER']);
      },
    );
    await press(tester, Strings.changeRoles);
    await press(tester, 'Trading operator');
    await press(tester, 'Researcher');
    await press(tester, Strings.saveRoles);
    expect(find.text(Strings.freshCode), findsOneWidget);
    await confirm(tester, '000000');
    expect(find.text(Strings.codeRefused), findsOneWidget);
    expect(changes(server, 'PUT', '/roles'), hasLength(1));
    await confirm(tester, FakeServer.totpCode);
    final sent = changes(server, 'PUT', '/roles');
    expect(sent, hasLength(2));
    expect(jsonDecode(sent.last.body), {
      'roles': ['RESEARCHER'],
    });
    expect(sent.map((r) => r.headers['Idempotency-Key']).toSet(), hasLength(1));
    // Back on the list, read again.
    expect(find.text(Strings.members), findsOneWidget);
    expect(server.calls('/v1/members'), hasLength(2));
  });

  testWidgets('no role at all cannot be saved', (tester) async {
    final server = await start(tester);
    await press(tester, Strings.changeRoles);
    await press(tester, 'Trading operator');
    await press(tester, Strings.saveRoles);
    expect(changes(server, 'PUT', '/roles'), isEmpty);
  });

  testWidgets('accounts are given to a person, and one that is gone is not sent back', (tester) async {
    final server = await start(
      tester,
      members: [
        memberJson(accounts: ['acc_closed']),
      ],
      prepare: (s) => s.answers['$member/accounts'] = (_) => memberJson(accounts: [paperId]),
    );
    await press(tester, Strings.accounts);
    await tester.tap(find.byType(CheckboxListTile));
    await settle(tester);
    await press(tester, Strings.saveAccounts);
    expect(jsonDecode(changes(server, 'PUT', '/accounts').single.body), {
      'account_ids': [paperId],
    });
  });

  testWidgets('removing a person is explained first', (tester) async {
    final server = await start(tester, prepare: (s) => s.answers['DELETE $member'] = (_) => {});
    await press(tester, Strings.remove);
    expect(find.text(Strings.removeDetail('Ravi Iyer')), findsOneWidget);
    expect(changes(server, 'DELETE', member), isEmpty);
    await press(tester, Strings.removePerson('Ravi Iyer'));
    expect(changes(server, 'DELETE', member), hasLength(1));
    expect(find.text(Strings.members), findsOneWidget);
  });

  testWidgets('an invitation shows its link once, to copy', (tester) async {
    final copied = <String>[];
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') copied.add((call.arguments as Map)['text'] as String);
      return null;
    });
    final server = await start(
      tester,
      prepare: (s) => s.answers['POST /v1/invitations'] = (_) => {
        'invitation': invitationJson(),
        'invitation_token': 'inv.a+b.secret',
      },
    );
    await press(tester, Strings.inviteSomeone);
    await tester.enterText(find.widgetWithText(TextField, Strings.email), ' new.person@example.test ');
    await press(tester, 'Researcher');
    await press(tester, Strings.createInvitation);
    expect(jsonDecode(changes(server, 'POST', '/v1/invitations').single.body), {
      'email': 'new.person@example.test',
      'roles': ['RESEARCHER'],
    });
    await press(tester, Strings.copyLink);
    expect(copied.single, 'https://api.test/accept-invitation?token=inv.a%2Bb.secret');
    await press(tester, Strings.done);
    expect(find.text(Strings.invitations), findsOneWidget);
  });

  testWidgets('a link lost on the way is said, and creating it again is a new request', (tester) async {
    var token = '';
    final server = await start(
      tester,
      prepare: (s) {
        s.dropOnce.add('POST /v1/invitations');
        s.answers['POST /v1/invitations'] = (_) => {'invitation': invitationJson(), 'invitation_token': token};
      },
    );
    await press(tester, Strings.inviteSomeone);
    await tester.enterText(find.widgetWithText(TextField, Strings.email), 'new.person@example.test');
    await press(tester, 'Researcher');
    await press(tester, Strings.createInvitation);
    await press(tester, Strings.createInvitation);
    expect(find.text(Strings.invitationLost), findsOneWidget);
    expect(find.textContaining('accept-invitation'), findsNothing);
    token = 'inv.new';
    await press(tester, Strings.createInvitation);
    expect(find.textContaining('token=inv.new'), findsOneWidget);
    final keys = [for (final r in changes(server, 'POST', '/v1/invitations')) r.headers['Idempotency-Key']];
    expect(keys[1], keys[0]);
    expect(keys[2], isNot(keys[0]));
  });

  testWidgets('a waiting invitation can be withdrawn', (tester) async {
    var status = 'PENDING';
    final server = await start(
      tester,
      prepare: (s) {
        s.answers['/v1/invitations'] = (_) => {
          'items': [invitationJson(status: status)],
        };
        s.answers['DELETE /v1/invitations/inv_1'] = (_) {
          status = 'REVOKED';
          return {};
        };
      },
    );
    await press(tester, Strings.withdraw);
    expect(changes(server, 'DELETE', '/v1/invitations/inv_1'), hasLength(1));
    expect(find.text('Withdrawn'), findsOneWidget);
    expect(find.text(Strings.withdraw), findsNothing);
  });

  Map<String, dynamic> eventJson(String action) => {
    'audit_id': 'aud_1',
    'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'actor_id': ravi,
    'actor_type': 'USER',
    'action': action,
    'resource_type': 'halt',
    'resource_id': 'hlt_1',
    'occurred_at': '2026-12-23T09:30:00Z',
    'correlation_id': 'c',
    'before': null,
    'after': {'scope': 'ACCOUNT'},
    'previous_hash': 'b' * 64,
    'record_hash': 'a' * 64,
  };

  testWidgets('V3-01.09: the audit list is filtered by the server, and a broken chain is a warning', (tester) async {
    var intact = true;
    final server = await start(
      tester,
      section: Strings.audit,
      prepare: (s) {
        s.answers['/v1/audit/events'] = (query) => {
          'items': [if (query['action'] != 'nothing') eventJson(query['action'] ?? 'risk.halt.created')],
        };
        s.answers['/v1/audit/integrity'] = (_) => {
          'intact': intact,
          'records_checked': 12,
          'head_hash': 'a' * 64,
          'first_broken_audit_id': intact ? null : 'aud_7',
        };
      },
    );
    expect(find.text('risk.halt.created'), findsWidgets);
    expect(find.text('By person $ravi'), findsOneWidget);
    await tester.enterText(find.widgetWithText(TextField, Strings.filterByAction), 'nothing');
    await press(tester, Strings.apply);
    expect(find.text(Strings.noRecordsHere), findsOneWidget);
    expect(server.calls('/v1/audit/events').last.url.queryParameters['action'], 'nothing');
    await press(tester, Strings.checkIntegrity);
    expect(find.text(Strings.auditIntact(12)), findsOneWidget);
    intact = false;
    await press(tester, Strings.checkIntegrity);
    expect(find.widgetWithText(WarningNote, Strings.auditBroken('aud_7', 12)), findsOneWidget);
    server.failing = {'/v1/audit/integrity'};
    await press(tester, Strings.checkIntegrity);
    expect(find.text(Strings.auditBroken('aud_7', 12)), findsNothing);
    expect(find.text(Strings.auditIntact(12)), findsNothing);
  });
}
