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
    await tester.pumpAndSettle();
  }

  testWidgets('signed out: the product name and the legal notice come from the brand', (tester) async {
    final t = buildSession();
    await pumpApp(tester, t.session);
    expect(find.text(brand.productName), findsOneWidget);
    expect(find.text(brand.legalNotice), findsOneWidget);
    expect(find.text(Strings.signInNotOpen), findsOneWidget);
  });

  testWidgets('a release build has no developer token field', (tester) async {
    final t = buildSession();
    await tester.pumpWidget(
      BrandScope(
        brand: brand,
        child: MaterialApp(home: SignInScreen(session: t.session, developerAccess: false)),
      ),
    );
    expect(find.byType(TextField), findsNothing);
    expect(find.text(Strings.developerAccess), findsNothing);
  });

  testWidgets('rule 7: every signed-in section shows the simulated strip', (tester) async {
    final t = buildSession(storedToken: 'stored-session');
    await pumpApp(tester, t.session);
    final strip = find.text('${brand.simulatedLabel} · ${Strings.paperOnly}');
    for (final section in [Strings.home, Strings.accounts, Strings.settings]) {
      await tester.tap(find.widgetWithText(NavigationDestination, section));
      await tester.pumpAndSettle();
      expect(strip, findsOneWidget, reason: section);
    }
  });

  testWidgets('home shows what the server says: who, live trading off, and what is available', (tester) async {
    final t = buildSession(storedToken: 'stored-session');
    await pumpApp(tester, t.session);
    expect(find.text('Asha Rao'), findsOneWidget);
    expect(find.text('${Strings.workspace}: Rao Family Office'), findsOneWidget);
    expect(find.text(Strings.liveTradingOff), findsOneWidget);
    expect(find.text('Paper trading'), findsNWidgets(2)); // the mode ceiling and the surface
    expect(find.text('${Strings.notAvailableYet} · Live trading disabled'), findsOneWidget);
  });

  testWidgets('rule 7: a simulated account carries the simulated badge', (tester) async {
    final t = buildSession(storedToken: 'stored-session');
    await pumpApp(tester, t.session);
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.accounts));
    await tester.pumpAndSettle();
    expect(find.text('Practice account'), findsOneWidget);
    expect(find.text('Paper account · INR · Paper trading · Active'), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsOneWidget);
  });

  testWidgets('a locked app shows the lock screen, not the workspace', (tester) async {
    final t = buildSession(storedToken: 'stored-session', appLock: true);
    t.auth.ownerPresent = false;
    await pumpApp(tester, t.session);
    expect(find.text(Strings.lockedTitle), findsOneWidget);
    expect(find.text('Asha Rao'), findsNothing);
    expect(t.server.requests, isEmpty);
  });

  testWidgets('the app switcher sees the logo, not the accounts', (tester) async {
    final t = buildSession(storedToken: 'stored-session');
    await pumpApp(tester, t.session);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    await tester.pump();
    expect(find.byType(PrivacyCover), findsOneWidget);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(find.byType(PrivacyCover), findsNothing);
  });

  testWidgets('sign out returns to the sign-in screen and erases the session', (tester) async {
    final t = buildSession(storedToken: 'stored-session');
    await pumpApp(tester, t.session);
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.settings));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.text(Strings.signOut), 200);
    await tester.tap(find.text(Strings.signOut));
    await tester.pumpAndSettle();
    expect(find.text(Strings.signInNotOpen), findsOneWidget);
    expect(t.store.accessToken, isNull);
  });
}
