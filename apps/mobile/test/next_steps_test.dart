// The assistant service finds what holds a person up (V3-03.13); these tests prove that the
// phone shows it, leads to it, and changes nothing before the person has pressed.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/bots.dart';
import 'package:aadhi_mobile/src/screens/orders.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

Map<String, dynamic> stepJson(String code, {String kind = 'ACT', String? action, String? subject}) => {
  'code': code,
  'kind': kind,
  'title': 'Title of $code',
  'text': 'What to do about $code.',
  'action': action,
  'subject_id': subject,
  'simulated': true,
};

void main() {
  Future<FakeServer> open(WidgetTester tester, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(400, 3000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  int asked(FakeServer server) => server.calls('/v1/assistant/next-steps').length;

  testWidgets('Home says nothing when nothing holds the person up', (tester) async {
    await open(tester, (s) {});
    expect(find.text(Strings.nextSteps), findsNothing);
  });

  testWidgets('each step has its words, and a button only where this version knows the way', (tester) async {
    await open(
      tester,
      (s) => s.nextSteps = [
        stepJson('BOT_STOPPED', action: 'OPEN_BOT', subject: 'bot_1'),
        stepJson('PAUSED_AFTER_LOSSES', kind: 'WAIT'),
        stepJson('LATER', kind: 'OFFER', action: 'NOT_KNOWN_HERE'),
        stepJson('ORDER_REFUSED', action: 'OPEN_ORDER'),
      ],
    );
    expect(find.textContaining('Title of'), findsNWidgets(4));
    expect(find.bySemanticsLabel(RegExp(Strings.stepKind(api.NextStepKindEnum.WAIT))), findsOneWidget);
    // One without a way, one unknown, and one that names no order have no button.
    expect(find.text(Strings.stepAction('OPEN_BOT')!), findsOneWidget);
    expect(find.text(Strings.stepAction('OPEN_ORDER')!), findsNothing);
    await tap(tester, find.text(Strings.stepAction('OPEN_BOT')!));
    expect(find.byType(BotScreen), findsOneWidget);
  });

  testWidgets('a refused order opens where it says why, and the steps are read again after', (tester) async {
    final server = await open(
      tester,
      (s) => s.nextSteps = [stepJson('ORDER_REFUSED', action: 'OPEN_ORDER', subject: 'ord_1')],
    );
    final before = asked(server);
    await tap(tester, find.text(Strings.stepAction('OPEN_ORDER')!));
    expect(find.byType(OrderScreen), findsOneWidget);
    await tester.pageBack();
    await settle(tester);
    expect(asked(server), before + 1);
  });

  testWidgets('careful limits are seen first and set with one press', (tester) async {
    final server = await open(
      tester,
      (s) => s
        ..riskPolicy = null
        ..nextSteps = [stepJson('NO_LIMITS', action: 'SET_LIMITS')],
    );
    await tap(tester, find.text(Strings.seeCarefulLimits));
    expect(find.text('Largest single order'), findsOneWidget);
    expect(server.requests.where((r) => r.method == 'PUT'), isEmpty);
    server.nextSteps = [];
    await tap(tester, find.text(Strings.useTheseLimits));
    final sent = server.requests.where((r) => r.method == 'PUT').toList();
    expect(sent, hasLength(1));
    expect(sent.single.headers['If-Match'], '"0"');
    expect(find.text(Strings.nextSteps), findsNothing, reason: 'back on Home, with nothing left to do');
  });

  testWidgets('the first step of a newcomer leads to the two questions', (tester) async {
    await open(
      tester,
      (s) => s
        ..accounts = []
        ..nextSteps = [stepJson('NO_ACCOUNT', kind: 'OFFER', action: 'GUIDED_START')],
    );
    await tap(tester, find.text(Strings.startWithTwoQuestions));
    expect(find.text(Strings.guidedQuestions), findsOneWidget);
    expect(find.text(Strings.guidedMakesAccount), findsOneWidget);
  });

  testWidgets('silence of a part of the platform is not called well', (tester) async {
    final server = await open(tester, (s) => s.nextStepsComplete = false);
    expect(find.text(Strings.nextStepsNotComplete), findsOneWidget);
    server.failing = {'/v1/assistant/next-steps'};
    await tap(tester, find.byTooltip(Strings.nextSteps));
    expect(find.text(Strings.nextStepsNone), findsNothing);
    expect(find.text(Strings.retry), findsOneWidget);
  });

  testWidgets('the button at the top answers in every section, also that there is nothing to do', (tester) async {
    await open(tester, (s) {});
    await openSection(tester, Strings.trade);
    await tap(tester, find.byTooltip(Strings.nextSteps));
    expect(find.text(Strings.nextStepsNone), findsOneWidget);
    await tap(tester, find.text(Strings.askAssistant));
    expect(find.text(Strings.assistant), findsWidgets);
  });
}
