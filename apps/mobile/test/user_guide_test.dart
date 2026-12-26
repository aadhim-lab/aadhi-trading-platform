// The user guide in the app is docs/user-guide.md, the same text as on the web and on GitHub.
import 'dart:io';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/guide.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

void main() {
  final source = File('../../docs/user-guide.md').readAsStringSync();
  final guide = Guide.parse(source);

  Iterable<String> bold(String title) => guide.sections
      .singleWhere((section) => section.title == title)
      .blocks
      .expand((block) => block.text)
      .where((part) => part.bold)
      .map((part) => part.text);

  testWidgets('it opens from Home, and every section opens in full', (tester) async {
    tester.view.physicalSize = const Size(320, 12000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await tester.tap(find.text(Strings.userGuideHint));
    await settle(tester);
    expect(find.textContaining('All money here is simulated.', findRichText: true), findsOneWidget);
    for (final section in guide.sections) {
      final tile = find.widgetWithText(ExpansionTile, section.title);
      await tester.ensureVisible(tile);
      await tester.tap(find.descendant(of: tile, matching: find.text(section.title)));
      await tester.pumpAndSettle();
      final last = section.blocks.last.text.map((part) => part.text).join();
      expect(find.text(last, findRichText: true), findsWidgets, reason: section.title);
    }
  });

  test('the copy in the app is the file in docs', () {
    expect(File(Guide.asset).readAsStringSync(), source, reason: 'run make brand');
  });

  test('it names only sections, buttons and headings that the app shows', () {
    final words = File('lib/src/strings.dart').readAsStringSync();
    final named = [
      ...bold('Where to find things'),
      ...bold('The easy way: guided start'),
      ...bold('Your own strategy'),
    ];
    expect(named.length, greaterThan(20));
    expect(named.where((name) => !words.contains("'$name")), isEmpty);
  });

  test('Markdown that the apps would show as raw signs is refused', () {
    for (final line in ['| a | b |', '[a](b)', '> a', '`a`', '  - a', '**a']) {
      expect(() => Guide.parse(line), throwsFormatException, reason: line);
    }
  });
}
