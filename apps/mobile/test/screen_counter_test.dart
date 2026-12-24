// V3-06.20, client side: which screens are opened is counted only for a person who allowed it.
// A count is a name from a closed list, and one that does not arrive is dropped in silence.
import 'dart:convert';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const choicePath = '/v1/me/product-analytics';
const eventsPath = '/v1/product-events';

void main() {
  Future<({FakeServer server, Consent consent})> start(WidgetTester tester, {bool allowed = false}) async {
    tester.view.physicalSize = const Size(400, 2400);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    final consent = t.server.consent..allowed = allowed;
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return (server: t.server, consent: consent);
  }

  List<String> counted(FakeServer server) => [
    for (final request in server.calls(eventsPath)) ...(jsonDecode(request.body)['screens'] as List).cast<String>(),
  ];

  Finder theSwitch() => find.widgetWithText(SwitchListTile, Strings.countScreens);
  bool isOn(WidgetTester tester) => tester.widget<SwitchListTile>(theSwitch()).value;

  testWidgets('nothing is counted before the person allows it', (tester) async {
    final t = await start(tester);
    await openSection(tester, Strings.portfolio);
    await openSection(tester, Strings.settings);
    expect(isOn(tester), isFalse);
    expect(find.text('Notice 1'), findsOneWidget);
    expect(counted(t.server), isEmpty);
  });

  testWidgets('allowed, it sends the names of opened screens and nothing else', (tester) async {
    final t = await start(tester, allowed: true);
    await openSection(tester, Strings.portfolio);
    await openSection(tester, Strings.portfolio);
    await openSection(tester, Strings.eligibility);
    // What may be traded has no name in the list, so it is not counted.
    expect(counted(t.server), ['HOME', 'PORTFOLIO']);
    expect(jsonDecode(t.server.calls(eventsPath).last.body), {
      'client': 'ANDROID',
      'screens': ['PORTFOLIO'],
    });
  });

  test('an iPhone is counted as one', () async {
    debugDefaultTargetPlatformOverride = TargetPlatform.iOS;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    final t = buildSession(signedIn: true);
    t.server.consent.allowed = true;
    await t.session.restore();
    await t.session.screens.opened(api.ProductScreen.HOME);
    expect(jsonDecode(t.server.calls(eventsPath).single.body)['client'], 'IOS');
  });

  testWidgets('switching it on counts from then, and off stops it at once', (tester) async {
    final t = await start(tester);
    await openSection(tester, Strings.settings);
    await tester.tap(theSwitch());
    await settle(tester);
    expect(isOn(tester), isTrue);
    expect(jsonDecode(t.server.calls(choicePath).last.body), {'allowed': true, 'notice_version': 1});
    expect(counted(t.server), isEmpty);
    await tester.pageBack();
    await settle(tester);
    await openSection(tester, Strings.markets);
    expect(counted(t.server), ['MARKETS']);
    await openSection(tester, Strings.settings);
    await tester.tap(theSwitch());
    await settle(tester);
    expect(isOn(tester), isFalse);
    await tester.pageBack();
    await settle(tester);
    await openSection(tester, Strings.trade);
    expect(counted(t.server), ['MARKETS', 'SETTINGS']);
    final keys = [for (final r in t.server.calls(choicePath)) ?r.headers['Idempotency-Key']];
    expect(keys.toSet(), hasLength(2));
  });

  testWidgets('a changed notice is shown and asked again', (tester) async {
    final t = await start(tester);
    await openSection(tester, Strings.settings);
    t.consent.version = 2;
    await tester.tap(theSwitch());
    await settle(tester);
    expect(isOn(tester), isFalse);
    expect(find.text(Strings.noticeChanged), findsOneWidget);
    expect(find.text('Notice 2'), findsOneWidget);
    await tester.tap(theSwitch());
    await settle(tester);
    expect(isOn(tester), isTrue);
    expect(find.text(Strings.noticeChanged), findsNothing);
  });

  testWidgets('a count that fails is neither shown nor sent again', (tester) async {
    final t = await start(tester, allowed: true);
    t.consent.eventsFail = true;
    await openSection(tester, Strings.markets);
    expect(tester.takeException(), isNull);
    expect(find.text('The server had a problem'), findsNothing);
    t.consent.eventsFail = false;
    await openSection(tester, Strings.trade);
    expect(counted(t.server), ['HOME', 'MARKETS', 'TRADE']);
  });

  test('another person on the same phone starts from their own answer', () async {
    final t = buildSession(signedIn: true);
    t.server.consent.allowed = true;
    await t.session.restore();
    await t.session.screens.opened(api.ProductScreen.HOME);
    expect(counted(t.server), ['HOME']);
    await t.session.signOut();
    expect(t.session.screens.choice, isNull);
    await t.session.screens.opened(api.ProductScreen.HOME);
    expect(counted(t.server), ['HOME']);
  });
}
