// The phone app itself, used by hand from outside: the acceptance tests of the platform
// (tests/acceptance/_phone.py) start this file, and tell it over a local connection what to tap,
// type and read. The app talks to the real services over HTTP. Only what belongs to the
// phone is a stand-in: the key store, the fingerprint reader, the file picker and the share sheet.
//
// It is not in test/, because it can only run when somebody drives it.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/api/live_feed.dart';
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/imports/tradebook_picker.dart';
import 'package:aadhi_mobile/src/reports/file_sharer.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import '../test/support/fakes.dart' show FakeDeviceAuth, FakePicker, MemorySessionStore, loadBrand;

class _Sharer implements FileSharer {
  final shared = <Map<String, String>>[];

  @override
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin}) async =>
      shared.add({'name': name, 'type': type, 'bytes': base64Encode(bytes)});
}

/// Carries out one request at a time. A request is one JSON object on one line, and so is its answer.
class _Robot {
  _Robot(this.tester);

  static const _patience = Duration(seconds: 20);

  final WidgetTester tester;
  final picker = FakePicker();
  final sharer = _Sharer();

  Future<void> _draw() => tester.pump(const Duration(milliseconds: 50));

  /// Real time passes here, as on a phone, so waiting is looking again until it is there.
  Future<void> _until(bool Function() done, String what) async {
    final watch = Stopwatch()..start();
    while (!done()) {
      if (watch.elapsed > _patience) throw StateError('$what. On the screen: ${texts()}');
      await _draw();
    }
  }

  Future<void> _calm() async {
    await _draw();
    await _until(
      () => find.byWidgetPredicate((w) => w is ProgressIndicator).evaluate().isEmpty,
      'the screen never finished loading',
    );
    for (var frames = 0; frames < 12; frames++) {
      await _draw(); // a page slides in for a third of a second
    }
  }

  /// Every text on the screen that is on top, from top to bottom as the widgets are built.
  List<String> texts() => [
    for (final element in find.byType(RichText).hitTestable().evaluate())
      (element.widget as RichText).text.toPlainText(includePlaceholders: false),
  ].map((text) => text.replaceAll(_icons, '').trim()).where((text) => text.isNotEmpty).toList();

  /// Icons are letters of a font of their own, in the ranges set aside for private use.
  static final _icons = RegExp(r'[\u{E000}-\u{F8FF}\u{F0000}-\u{FFFFD}]', unicode: true);

  Finder _named(String name) {
    for (final finder in [find.text(name), find.byTooltip(name), find.bySemanticsLabel(name)]) {
      if (finder.evaluate().isNotEmpty) return finder;
    }
    return find.textContaining(name);
  }

  /// Scrolls the screen on top until [name] can be touched.
  Future<Finder> _reach(String name) async {
    await _until(() {
      if (_named(name).evaluate().isNotEmpty) return true;
      // A list builds only what is near the screen, so go down page by page.
      for (final list in find.byType(Scrollable).hitTestable().evaluate()) {
        final position = ((list as StatefulElement).state as ScrollableState).position;
        if (position.axis != Axis.vertical || position.maxScrollExtent == 0) continue;
        final atTheEnd = position.pixels >= position.maxScrollExtent;
        position.jumpTo(atTheEnd ? 0 : (position.pixels + 300).clamp(0, position.maxScrollExtent));
      }
      return false;
    }, 'there is no "$name"');
    // A page is often named like its button, and it is the button that is meant.
    final button = find.ancestor(of: find.text(name), matching: find.bySubtype<ButtonStyleButton>());
    final target = (button.evaluate().isEmpty ? _named(name) : button).last;
    await tester.ensureVisible(target);
    await _draw();
    return target;
  }

  Future<Object?> obey(Map<String, dynamic> request) async {
    final name = request['name'] as String? ?? '';
    switch (request['do']) {
      case 'tap':
        await tester.tap(await _reach(name));
        await _calm();
      case 'enter':
        await _reach(name);
        final field = find.widgetWithText(TextField, name);
        await tester.ensureVisible(field.first);
        await tester.enterText(field.first, request['value'] as String);
        await _draw();
      case 'section':
        if (find.widgetWithText(NavigationDestination, name).evaluate().isEmpty) {
          await tester.tap(find.widgetWithText(NavigationDestination, Strings.more));
          await _calm();
          await tester.tap(await _reach(name));
        } else {
          await tester.tap(find.widgetWithText(NavigationDestination, name));
        }
        await _calm();
      case 'wait':
        await _until(() => find.textContaining(name).evaluate().isNotEmpty, 'there is no "$name"');
      case 'reach':
        await _reach(name);
      case 'back':
        await tester.pageBack();
        await _calm();
      case 'choose_file':
        picker.next = PickedTradebook(name: name, bytes: base64Decode(request['value'] as String));
      case 'shared':
        return sharer.shared;
      case 'texts':
        await _calm();
      default:
        throw ArgumentError('unknown request ${request['do']}');
    }
    return texts();
  }
}

void main() {
  LiveTestWidgetsFlutterBinding.ensureInitialized().framePolicy = LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;
  final address = Platform.environment['ROBOT_API'];
  final port = int.tryParse(Platform.environment['ROBOT_PORT'] ?? '');

  testWidgets('somebody uses the app', (tester) async {
    if (address == null || port == null) fail('started by tests/acceptance/_phone.py only');
    HttpOverrides.global = null; // the real network, on this machine
    tester.view.physicalSize = const Size(1236, 2745);
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.reset);

    final robot = _Robot(tester);
    final session = SessionController(
      store: MemorySessionStore(),
      deviceAuth: FakeDeviceAuth(),
      backend: Backend(baseUrl: address),
      liveConnector: openWebSocket,
    );
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: session, picker: robot.picker, sharer: robot.sharer));
    await session.restore();

    final socket = await Socket.connect(InternetAddress.loopbackIPv4, port);
    final requests = socket.cast<List<int>>().transform(utf8.decoder).transform(const LineSplitter());
    await for (final line in requests) {
      final request = jsonDecode(line) as Map<String, dynamic>;
      if (request['do'] == 'end') break;
      Map<String, Object?> answer;
      try {
        answer = {'ok': await robot.obey(request)};
      } on Object catch (error) {
        answer = {'error': '$error'};
      }
      final broken = tester.takeException();
      if (broken != null) answer = {'error': 'the app reported: $broken'};
      socket.writeln(jsonEncode(answer));
      await socket.flush();
    }
    socket.destroy();
    await tester.pumpWidget(const SizedBox());
  }, timeout: const Timeout(Duration(minutes: 10)));
}
