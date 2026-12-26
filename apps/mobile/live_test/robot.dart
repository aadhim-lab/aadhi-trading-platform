// The phone app itself, used by hand from outside: the acceptance tests of the platform
// (tests/acceptance/_phone.py) tell it over a local connection what to tap, type and read. The
// app talks to the real services over HTTP. The file picker and the share sheet are stand-ins,
// because they belong to other apps.
//
// It starts in two ways: robot_test.dart here, on this machine, and
// integration_test/robot_test.dart, inside the installed app on an emulator or a phone.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/api/live_feed.dart';
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/imports/tradebook_picker.dart';
import 'package:aadhi_mobile/src/reports/file_sharer.dart';
import 'package:aadhi_mobile/src/brand/brand.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import '../test/support/fakes.dart' show FakePicker;

class _Sharer implements FileSharer {
  final shared = <Map<String, String>>[];

  @override
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin}) async =>
      shared.add({'name': name, 'type': type, 'bytes': base64Encode(bytes)});
}

/// Carries out one request at a time. A request is one JSON object on one line, and so is its answer.
class _Robot {
  _Robot(this.tester, this.beforeDrawing);

  /// A guided start says itself that its tests take a minute or two.
  static const _patience = Duration(minutes: 2);

  final WidgetTester tester;
  final void Function()? beforeDrawing;
  final picker = FakePicker();
  final sharer = _Sharer();

  Future<void> _draw() {
    beforeDrawing?.call();
    return tester.pump(const Duration(milliseconds: 50));
  }

  /// Real time passes here, as on a phone, so waiting is looking again until it is there.
  Future<void> _until(bool Function() done, String what) async {
    final watch = Stopwatch()..start();
    while (!done()) {
      if (watch.elapsed > _patience) {
        throw StateError('$what. On the screen: ${texts()}. Further up or down: ${_offScreen()}');
      }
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
  List<String> texts() => _read(find.byType(RichText).hitTestable());

  /// What is built and not to be seen, such as a failure notice above or below: it tells why
  /// something never came.
  List<String> _offScreen() {
    final seen = texts().toSet();
    return _read(find.byType(RichText)).where((text) => !seen.contains(text)).toList();
  }

  static List<String> _read(Finder found) => [
    for (final element in found.evaluate()) (element.widget as RichText).text.toPlainText(includePlaceholders: false),
  ].map((text) => text.replaceAll(_icons, '').trim()).where((text) => text.isNotEmpty).toList();

  /// Icons are letters of a font of their own, in the ranges set aside for private use.
  static final _icons = RegExp(r'[\u{E000}-\u{F8FF}\u{F0000}-\u{FFFFD}]', unicode: true);

  Finder _named(String name) {
    final described = find.byWidgetPredicate((w) => w is Semantics && (w.properties.label ?? '').startsWith(name));
    for (final finder in [find.text(name), find.byTooltip(name), described]) {
      if (finder.evaluate().isNotEmpty) return finder;
    }
    return find.textContaining(name);
  }

  /// Goes a step down, and back to the top after the end: a list builds only what is near.
  void _scrollOn() {
    for (final list in find.byType(Scrollable).hitTestable().evaluate()) {
      final position = ((list as StatefulElement).state as ScrollableState).position;
      if (position.axis != Axis.vertical || position.maxScrollExtent == 0) continue;
      final atTheEnd = position.pixels >= position.maxScrollExtent;
      position.jumpTo(atTheEnd ? 0 : (position.pixels + 300).clamp(0, position.maxScrollExtent));
    }
  }

  /// Scrolls the screen on top until [name] can be touched.
  Future<Finder> _reach(String name) async {
    await _until(() {
      if (_named(name).evaluate().isNotEmpty) return true;
      _scrollOn();
      return false;
    }, 'there is no "$name"');
    // A page is often named like its button, and it is the button that is meant.
    final button = find.ancestor(of: find.text(name), matching: find.bySubtype<ButtonStyleButton>());
    final target = (button.evaluate().isEmpty ? _named(name) : button).last;
    await _still(target);
    return target;
  }

  /// `last` of nothing is an error, not an empty answer.
  static bool _there(Finder target) {
    try {
      return target.evaluate().isNotEmpty;
    } on StateError {
      return false;
    }
  }

  /// Brings [target] into view and waits until it stays there, and until it is [ready]. A
  /// keyboard that slides in moves and covers the page for a while, so look again until then.
  Future<void> _still(Finder target, {bool Function()? ready}) async {
    Rect? before;
    var rested = 0;
    await _until(() {
      if (!_there(target)) {
        _scrollOn(); // it was left out of a list that has less room now
        return false;
      }
      final now = tester.getRect(target);
      final fine = now == before && (ready == null || ready());
      rested = fine ? rested + 1 : 0;
      before = now;
      if (!fine) unawaited(tester.ensureVisible(target));
      return rested > 5;
    }, 'it cannot be used where it is');
  }

  /// Touches [target] as a person does: once it can be used, and only where it can be hit.
  Future<void> _tap(Finder target) async {
    final button = find.ancestor(of: target, matching: find.bySubtype<ButtonStyleButton>(), matchRoot: true);
    await _still(
      target,
      ready: () =>
          target.hitTestable().evaluate().isNotEmpty &&
          (button.evaluate().isEmpty || tester.widget<ButtonStyleButton>(button.first).enabled),
    );
    await tester.tap(target);
    await _calm();
  }

  /// The first [name] under [heading]: a list repeats the same button for each of its rows.
  Future<Finder> _below(String heading, String name) async {
    final from = tester.getRect(await _reach(heading)).bottom;
    final all = find.text(name);
    await _until(() => all.evaluate().isNotEmpty, 'there is no "$name"');
    for (var at = 0; at < all.evaluate().length; at++) {
      if (tester.getRect(all.at(at)).top < from) continue;
      await _still(all.at(at));
      return all.at(at);
    }
    throw StateError('there is no "$name" under "$heading"');
  }

  Future<Object?> obey(Map<String, dynamic> request) async {
    final name = request['name'] as String? ?? '';
    switch (request['do']) {
      case 'tap':
        final after = request['value'] as String? ?? '';
        await _tap(after.isEmpty ? await _reach(name) : await _below(after, name));
      case 'touch':
        final area = tester.getRect(await _reach(name));
        final across = double.parse(request['value'] as String);
        await tester.tapAt(Offset(area.left + area.width * across, area.center.dy));
        await _calm();
      case 'enter':
        await _reach(name);
        final field = find.widgetWithText(TextField, name);
        await tester.ensureVisible(field.first);
        await tester.enterText(field.first, request['value'] as String);
        await _draw();
      case 'section':
        // The bar is on the first page only, so leave what was opened from it.
        while (find.byType(NavigationDestination).hitTestable().evaluate().isEmpty) {
          await tester.pageBack();
          await _calm();
        }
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

/// Connects to [port] of this machine. The first request, `start`, names the address of the
/// services; the app is then opened and does what is asked, until it is told to end.
Future<void> serveRobot(
  WidgetTester tester, {
  required int port,
  required Brand brand,
  required SessionStore store,
  required DeviceAuth deviceAuth,
  void Function()? beforeDrawing,
}) async {
  HttpOverrides.global = null; // the real network
  WidgetController.hitTestWarningShouldBeFatal = true; // a touch that lands elsewhere is an error
  final robot = _Robot(tester, beforeDrawing);

  Future<void> open(String address) async {
    final session = SessionController(
      store: store,
      deviceAuth: deviceAuth,
      backend: Backend(baseUrl: address),
      liveConnector: openWebSocket,
    );
    await tester.pumpWidget(AadhiApp(brand: brand, session: session, picker: robot.picker, sharer: robot.sharer));
    await session.restore();
  }

  final socket = await Socket.connect(InternetAddress.loopbackIPv4, port);
  final requests = socket.cast<List<int>>().transform(utf8.decoder).transform(const LineSplitter());
  await for (final line in requests) {
    final request = jsonDecode(line) as Map<String, dynamic>;
    if (request['do'] == 'end') break;
    Map<String, Object?> answer;
    try {
      if (request['do'] == 'start') await open(request['name'] as String);
      answer = {'ok': request['do'] == 'start' ? null : await robot.obey(request)};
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
}
