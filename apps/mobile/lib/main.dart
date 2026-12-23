import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'src/api/backend.dart';
import 'src/api/live_feed.dart';
import 'src/app.dart';
import 'src/app_config.dart';
import 'src/brand/brand.dart';
import 'src/session/session_controller.dart';
import 'src/session/stores.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final brand = await Brand.load(rootBundle);
  final config = AppConfig.fromEnvironment(brand);
  final session = SessionController(
    store: SecureSessionStore(),
    deviceAuth: LocalDeviceAuth(),
    backend: Backend(baseUrl: config.apiBaseUrl),
    liveConnector: openWebSocket,
  );
  runApp(AadhiApp(brand: brand, session: session));
  await session.restore();
}
