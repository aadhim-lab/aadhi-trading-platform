// Rule 9: brand in one place. Evidence for V3-05.12 (the app talks to quant.aadhi.io only).
import 'dart:io';

import 'package:aadhi_mobile/src/app_config.dart';
import 'package:aadhi_mobile/src/brand/brand.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

void main() {
  test('the app reads name, colours, notice and domain from packages/brand/brand.json', () {
    final brand = loadBrand();
    expect(brand.productName, isNotEmpty);
    expect(brand.shortName, isNotEmpty);
    expect(brand.legalNotice.toLowerCase(), contains('simulated'));
    expect(brand.simulatedLabel, isNotEmpty);
    expect(brand.colors.primary.a, 1.0);
    expect(brand.colors.simulated, isNot(brand.colors.primary));
  });

  test('a brand file without a colour or a name is refused, not silently defaulted', () {
    expect(() => Brand.fromJson({'product_name': 'X'}), throwsFormatException);
    expect(
      () => BrandColors.fromJson({'primary': 'teal'}),
      throwsA(isA<FormatException>().having((e) => e.message, 'message', contains('primary'))),
    );
  });

  test('V3-05.12: the backend address comes from the brand domain', () {
    final brand = loadBrand();
    final config = AppConfig.resolve(brand: brand, override: '', release: true);
    expect(config.apiBaseUrl, 'https://${brand.domain}/api');
  });

  test('a release build refuses a backend that is not HTTPS; a debug build may use a local one', () {
    final brand = loadBrand();
    const local = 'http://10.0.2.2:8080/api/';
    expect(() => AppConfig.resolve(brand: brand, override: local, release: true), throwsArgumentError);
    expect(AppConfig.resolve(brand: brand, override: local, release: false).apiBaseUrl, 'http://10.0.2.2:8080/api');
    expect(() => AppConfig.resolve(brand: brand, override: 'not a url', release: false), throwsArgumentError);
  });

  test('no screen hard-codes the product name, the domain or a brand colour', () {
    final brand = loadBrand();
    final hexColour = RegExp(r'0x[0-9A-Fa-f]{8}|#[0-9A-Fa-f]{6}\b');
    final offenders = <String>[];
    for (final file in Directory('lib').listSync(recursive: true).whereType<File>()) {
      if (!file.path.endsWith('.dart')) continue;
      final code = file.readAsLinesSync().where((line) => !line.trimLeft().startsWith('//')).join('\n');
      if (code.contains(brand.productName) || code.contains(brand.domain)) {
        offenders.add('${file.path}: name or domain');
      }
      if (file.path.endsWith('brand/brand.dart')) continue; // parses the colours; 0xFF000000 is the alpha mask
      if (hexColour.hasMatch(code)) offenders.add('${file.path}: colour');
    }
    expect(offenders, isEmpty);
  });
}
