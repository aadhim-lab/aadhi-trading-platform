// V3-03.15, client side: every section stays whole with text twice as large on a small phone.
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  for (final scale in [1.0, 1.1, 1.3, 2.0]) {
    for (final section in [
      Strings.home,
      Strings.markets,
      Strings.trade,
      Strings.portfolio,
      Strings.accounts,
      Strings.risk,
      Strings.strategies,
      Strings.bots,
      Strings.opportunities,
      Strings.costs,
      Strings.assistant,
      Strings.reports,
      Strings.people,
      Strings.audit,
      Strings.usage,
      Strings.userGuide,
      Strings.settings,
    ]) {
      testWidgets('$section, text x$scale', (tester) async {
        tester.view.physicalSize = const Size(320, 6000);
        tester.view.devicePixelRatio = 1;
        addTearDown(tester.view.reset);
        tester.platformDispatcher.textScaleFactorTestValue = scale;
        addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
        final t = buildSession(signedIn: true);
        t.server.me['membership'] = {
          ...t.server.me['membership'] as Map<String, dynamic>,
          'roles': ['RETAIL_TRADER', 'TENANT_ADMIN'],
        };
        await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
        await tester.runAsync(t.session.restore);
        await settle(tester);
        if (section != Strings.home) await openSection(tester, section);
        final label = tester.getRect(find.textContaining(Strings.paperOnly).last);
        expect(label.left, greaterThanOrEqualTo(0));
        expect(label.right, lessThanOrEqualTo(320));
        // An overflow anywhere fails the test by itself.
      });
    }
  }
}
