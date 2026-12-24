// Starts the robot on this machine, on a screen of a phone's size. The key store and the
// fingerprint reader are stand-ins too. It is not in test/, because it only runs when somebody
// drives it.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import '../test/support/fakes.dart' show FakeDeviceAuth, MemorySessionStore, loadBrand;
import 'robot.dart';

void main() {
  LiveTestWidgetsFlutterBinding.ensureInitialized().framePolicy = LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;
  final address = Platform.environment['ROBOT_API'];
  final port = int.tryParse(Platform.environment['ROBOT_PORT'] ?? '');

  testWidgets('somebody uses the app', (tester) async {
    if (address == null || port == null) fail('started by tests/acceptance/_phone.py only');
    tester.view.physicalSize = const Size(1236, 2745);
    tester.view.devicePixelRatio = 3;
    addTearDown(tester.view.reset);
    await serveRobot(
      tester,
      address: address,
      port: port,
      brand: loadBrand(),
      store: MemorySessionStore(),
      deviceAuth: FakeDeviceAuth(),
    );
  }, timeout: const Timeout(Duration(minutes: 10)));
}
