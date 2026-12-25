// Starts the robot on this machine, on a screen of a phone's size. The key store and the
// fingerprint reader are stand-ins too. It is not in test/, because it only runs when somebody
// drives it.
import 'dart:convert';
import 'dart:io';

import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import '../test/support/fakes.dart' show FakeDeviceAuth, MemorySessionStore, loadBrand;
import 'robot.dart';

/// Stands in for the phone's key store when the app is to be opened again: it keeps what it is
/// given in a file of the test.
class _FileSessionStore extends MemorySessionStore {
  _FileSessionStore(this.file) {
    if (!file.existsSync()) return;
    final kept = jsonDecode(file.readAsStringSync()) as Map<String, dynamic>;
    session = StoredSession(access: kept['access'] as String, refresh: kept['refresh'] as String);
  }

  final File file;

  @override
  Future<void> write(StoredSession session) async {
    await super.write(session);
    file.writeAsStringSync(jsonEncode({'access': session.access, 'refresh': session.refresh}));
  }

  @override
  Future<void> clear() async {
    await super.clear();
    if (file.existsSync()) file.deleteSync();
  }
}

void main() {
  LiveTestWidgetsFlutterBinding.ensureInitialized().framePolicy = LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;
  final kept = Platform.environment['ROBOT_STORE'];
  final port = int.tryParse(Platform.environment['ROBOT_PORT'] ?? '');

  testWidgets('somebody uses the app', (tester) async {
    if (port == null) fail('started by tests/acceptance/_phone.py only');
    tester.view.physicalSize = const Size(1236, 2745);
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.reset);
    // A keyboard that covers the lower part of the screen, half a second after a field asks.
    var waiting = 0;
    var shown = false;
    void keyboard() {
      if (tester.testTextInput.isVisible == shown) {
        waiting = 0;
      } else if (++waiting > 10) {
        shown = !shown;
        tester.view.viewInsets = shown ? const FakeViewPadding(bottom: 1000) : FakeViewPadding.zero;
      }
    }

    await serveRobot(
      tester,
      port: port,
      brand: loadBrand(),
      store: kept == null ? MemorySessionStore() : _FileSessionStore(File(kept)),
      deviceAuth: FakeDeviceAuth(),
      beforeDrawing: keyboard,
    );
  }, timeout: const Timeout(Duration(minutes: 10)));
}
