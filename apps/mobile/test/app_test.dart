// Rule 7: simulated is labelled on every screen that carries trading results.
// AT-02 (client parity) starts here: the same sign-in, workspace and wording as the web app.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/gate_screens.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final brand = loadBrand();

  Future<void> pumpApp(WidgetTester tester, SessionController session) async {
    await tester.pumpWidget(AadhiApp(brand: brand, session: session));
    await tester.runAsync(session.restore);
    await settle(tester);
  }

  Future<void> enter(WidgetTester tester, String label, String text) =>
      tester.enterText(find.widgetWithText(TextField, label), text);

  /// Taps a button and lets the request it starts finish.
  Future<void> press(WidgetTester tester, Finder target) async {
    await tester.ensureVisible(target);
    await tester.pumpAndSettle(); // the scroll takes effect with the next frame
    await tester.tap(target);
    await settle(tester);
  }

  final signInButton = find.widgetWithText(FilledButton, Strings.signIn);
  final continueButton = find.widgetWithText(FilledButton, Strings.next);

  testWidgets('signed out: the product name and the legal notice come from the brand', (tester) async {
    final t = buildSession();
    await pumpApp(tester, t.session);
    expect(find.text(brand.productName), findsOneWidget);
    expect(find.text(brand.legalNotice), findsOneWidget);
    expect(signInButton, findsOneWidget);
  });

  testWidgets('AT-02 sign-in: email and password, then the authenticator code, opens the workspace', (tester) async {
    final t = buildSession();
    await pumpApp(tester, t.session);
    await enter(tester, Strings.email, FakeServer.email);
    await enter(tester, Strings.password, 'wrong password');
    await press(tester, signInButton);
    expect(find.text('Email or password is not correct.'), findsOneWidget);
    expect(t.store.session, isNull);

    await enter(tester, Strings.password, FakeServer.password);
    await press(tester, signInButton);
    expect(find.text(Strings.codeTitle), findsOneWidget);
    expect(find.widgetWithText(TextField, Strings.password), findsNothing);

    await enter(tester, Strings.code, '000000');
    await press(tester, continueButton);
    expect(find.text('That code is not correct.'), findsOneWidget);

    await enter(tester, Strings.code, FakeServer.totpCode);
    await press(tester, continueButton);
    expect(find.text('Asha Rao'), findsOneWidget);
    expect(t.store.session!.refresh, t.server.validRefresh);
  });

  testWidgets('V3-15.01 first sign-in: set up the authenticator app, save recovery codes, then enter', (tester) async {
    final t = buildSession();
    t.server.enrolled = false;
    await pumpApp(tester, t.session);
    await enter(tester, Strings.email, FakeServer.email);
    await enter(tester, Strings.password, FakeServer.password);
    await press(tester, signInButton);
    expect(find.text(Strings.enrolTitle), findsOneWidget);
    expect(find.text('JBSWY3DPEHPK3PXP'), findsOneWidget);

    await enter(tester, Strings.code, FakeServer.totpCode);
    await press(tester, continueButton);
    expect(find.text(Strings.recoveryTitle), findsOneWidget);
    expect(find.text('rc-cccc-dddd'), findsOneWidget);
    // Not signed in, and nothing stored, until the codes are acknowledged.
    expect(t.store.session, isNull);
    expect(tester.widget<FilledButton>(continueButton).onPressed, isNull);

    await tester.ensureVisible(find.text(Strings.recoverySaved));
    await tester.tap(find.text(Strings.recoverySaved));
    await tester.pump();
    await press(tester, continueButton);
    expect(find.text('Asha Rao'), findsOneWidget);
  });

  testWidgets('a recovery code signs in when the authenticator app is not to hand', (tester) async {
    final t = buildSession();
    await pumpApp(tester, t.session);
    await enter(tester, Strings.email, FakeServer.email);
    await enter(tester, Strings.password, FakeServer.password);
    await press(tester, signInButton);
    await press(tester, find.text(Strings.useRecoveryCode));
    await enter(tester, Strings.recoveryCode, FakeServer.recoveryCode);
    await press(tester, continueButton);
    expect(find.text('Asha Rao'), findsOneWidget);
    final sent = t.server.calls('/v1/auth/mfa/verify').last.body;
    expect(sent, contains('"recovery_code":"${FakeServer.recoveryCode}"'));
    expect(sent, contains('"code":null')); // exactly one of the two is sent
  });

  testWidgets('rule 7: every signed-in section shows the simulated strip', (tester) async {
    final t = buildSession(signedIn: true);
    await pumpApp(tester, t.session);
    final strip = find.text('${brand.simulatedLabel} · ${Strings.paperOnly}');
    for (final section in [Strings.home, Strings.markets, Strings.trade, Strings.portfolio, Strings.more]) {
      await openSection(tester, section);
      expect(strip, findsOneWidget, reason: section);
      expect(find.byTooltip(Strings.emergencyStop), findsOneWidget, reason: section);
    }
    for (final section in [Strings.accounts, Strings.risk, Strings.settings]) {
      await openSection(tester, section);
      expect(strip, findsOneWidget, reason: section);
      expect(find.byTooltip(Strings.emergencyStop), findsOneWidget, reason: section);
      await tester.pageBack();
      await settle(tester);
    }
  });

  testWidgets('home shows what the server says: who, live trading off, and what is available', (tester) async {
    final t = buildSession(signedIn: true);
    await pumpApp(tester, t.session);
    expect(find.text('Asha Rao'), findsOneWidget);
    expect(find.text('${Strings.workspace}: Rao Family Office'), findsOneWidget);
    expect(find.text(Strings.liveTradingOff), findsOneWidget);
    expect(find.text('Paper'), findsOneWidget); // the mode ceiling
    expect(find.text('Paper trading'), findsOneWidget); // the surface
    expect(find.text('${Strings.notAvailableYet} · Live trading disabled'), findsOneWidget);
  });

  testWidgets('rule 7: a simulated account carries the simulated badge', (tester) async {
    final t = buildSession(signedIn: true);
    await pumpApp(tester, t.session);
    await openSection(tester, Strings.accounts);
    expect(find.text('Practice account'), findsOneWidget);
    expect(find.text('Paper account · INR · Paper · Active'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsOneWidget);
  });

  testWidgets('a locked app shows the lock screen, not the workspace', (tester) async {
    final t = buildSession(signedIn: true, appLock: true);
    t.auth.ownerPresent = false;
    await pumpApp(tester, t.session);
    expect(find.text(Strings.lockedTitle), findsOneWidget);
    expect(find.text('Asha Rao'), findsNothing);
    expect(t.server.requests, isEmpty);
  });

  testWidgets('the app switcher sees the logo, not the accounts', (tester) async {
    final t = buildSession(signedIn: true);
    await pumpApp(tester, t.session);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    expect(find.byType(PrivacyCover), findsOneWidget);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(find.byType(PrivacyCover), findsNothing);
  });

  testWidgets('sign out revokes the session on the server and erases it from the phone', (tester) async {
    final t = buildSession(signedIn: true);
    await pumpApp(tester, t.session);
    await openSection(tester, Strings.settings);
    await tester.scrollUntilVisible(find.text(Strings.signOut), 200);
    await press(tester, find.text(Strings.signOut));
    expect(signInButton, findsOneWidget);
    expect(t.store.session, isNull);
    expect(t.server.revoked, ['refresh-1']);
  });
}
