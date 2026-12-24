// Starts the robot inside the app as it is installed on an emulator or a phone, with the
// phone's own key store and screen lock. tests/acceptance/_phone.py connects these two ports of
// the phone to this machine; they never change, so the app is built once.
import 'package:aadhi_mobile/src/brand/brand.dart';
import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';

import '../live_test/robot.dart';

void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized().framePolicy =
      LiveTestWidgetsFlutterBindingFramePolicy.fullyLive;

  testWidgets('somebody uses the app', (tester) async {
    await serveRobot(
      tester,
      address: 'http://127.0.0.1:18080',
      port: 18081,
      brand: await Brand.load(rootBundle),
      store: SecureSessionStore(),
      deviceAuth: LocalDeviceAuth(),
    );
  }, timeout: const Timeout(Duration(minutes: 10)));
}
