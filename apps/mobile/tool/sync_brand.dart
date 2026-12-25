// Copies the brand (name, colours, logos, app icon) from packages/brand into this app, and the
// user guide from docs/user-guide.md.
//
// Brand lives in one place: packages/brand/brand.json (execution plan rule 9). Nothing this
// script writes is committed; run it before every build and test (`make brand`).
//
//   dart run tool/sync_brand.dart
import 'dart:convert';
import 'dart:io';

import 'package:image/image.dart' as img;

const _androidIconSizes = {'mdpi': 48, 'hdpi': 72, 'xhdpi': 96, 'xxhdpi': 144, 'xxxhdpi': 192};

final _metadata = RegExp(r'<metadata>.*?</metadata>', dotAll: true);

void main() {
  final app = File.fromUri(Platform.script).parent.parent;
  final brandDir = Directory('${app.path}/../../packages/brand');
  final brandFile = File('${brandDir.path}/brand.json');
  final brand = jsonDecode(brandFile.readAsStringSync()) as Map<String, dynamic>;
  final logos = (brand['logos'] as Map<String, dynamic>).cast<String, String>();

  // 1. Flutter assets: the brand file and the logos the screens draw.
  final assets = Directory('${app.path}/assets/brand')..createSync(recursive: true);
  brandFile.copySync('${assets.path}/brand.json');
  for (final key in ['logo_light', 'logo_dark', 'mark_light', 'mark_dark']) {
    // Drop the embedded provenance block: the renderer ignores it and it is most of the file.
    final svg = File('${brandDir.path}/${logos[key]}').readAsStringSync();
    File('${assets.path}/$key.svg').writeAsStringSync(svg.replaceAll(_metadata, ''));
  }

  // 2. Launcher icons for both platforms, resized from the one 1024 px master.
  final master = img.decodePng(File('${brandDir.path}/${logos['app_icon_1024']}').readAsBytesSync());
  if (master == null || master.width != 1024 || master.height != 1024) {
    stderr.writeln('brand: logos.app_icon_1024 must be a 1024 x 1024 PNG');
    exit(1);
  }
  // The App Store refuses icons with an alpha channel.
  final opaque = master.numChannels == 3 ? master : master.convert(numChannels: 3);
  void writeIcon(String path, int size) {
    final icon = size == 1024
        ? opaque
        : img.copyResize(opaque, width: size, height: size, interpolation: img.Interpolation.average);
    File(path)
      ..createSync(recursive: true)
      ..writeAsBytesSync(img.encodePng(icon));
  }

  final res = '${app.path}/android/app/src/main/res';
  _androidIconSizes.forEach((density, size) => writeIcon('$res/mipmap-$density/ic_launcher.png', size));

  final iconSet = '${app.path}/ios/Runner/Assets.xcassets/AppIcon.appiconset';
  final contents = jsonDecode(File('$iconSet/Contents.json').readAsStringSync()) as Map<String, dynamic>;
  for (final entry in (contents['images'] as List<dynamic>).cast<Map<String, dynamic>>()) {
    final points = double.parse((entry['size'] as String).split('x').first);
    final scale = int.parse((entry['scale'] as String).replaceAll('x', ''));
    writeIcon('$iconSet/${entry['filename']}', (points * scale).round());
  }

  // 3. The name iOS shows under the icon. Android reads brand.json in build.gradle.kts.
  final shortName = (brand['short_name'] ?? brand['product_name']) as String;
  File('${app.path}/ios/Flutter/Brand.xcconfig').writeAsStringSync(
    '// Written by tool/sync_brand.dart from packages/brand/brand.json. Not committed.\n'
    'APP_DISPLAY_NAME=$shortName\n',
  );

  // 4. The user guide, the same text as on the web and in the repository.
  Directory('${app.path}/assets/guide').createSync(recursive: true);
  File('${app.path}/../../docs/user-guide.md').copySync('${app.path}/assets/guide/user-guide.md');

  stdout.writeln('brand: ${brand['product_name']} copied into apps/mobile');
}
