import 'package:flutter/foundation.dart';

import 'brand/brand.dart';

/// Where the app finds the backend.
///
/// The address defaults to the `api` address of the brand domain. The API under the web app's own
/// address answers only browsers that signed in there. A developer can point a debug build at a local
/// backend with `--dart-define=API_BASE_URL=http://10.0.2.2:8080/api`. A release build
/// refuses anything that is not HTTPS.
class AppConfig {
  AppConfig({required this.apiBaseUrl});

  factory AppConfig.fromEnvironment(Brand brand) =>
      AppConfig.resolve(brand: brand, override: const String.fromEnvironment('API_BASE_URL'), release: kReleaseMode);

  factory AppConfig.resolve({required Brand brand, required String override, required bool release}) {
    final address = override.isEmpty ? 'https://api.${brand.domain}' : override;
    final uri = Uri.tryParse(address);
    if (uri == null || !uri.hasAuthority || (uri.scheme != 'https' && uri.scheme != 'http')) {
      throw ArgumentError.value(address, 'API_BASE_URL', 'not a web address');
    }
    if (release && uri.scheme != 'https') {
      throw ArgumentError.value(address, 'API_BASE_URL', 'a release build talks HTTPS only');
    }
    return AppConfig(apiBaseUrl: address.endsWith('/') ? address.substring(0, address.length - 1) : address);
  }

  final String apiBaseUrl;
}
