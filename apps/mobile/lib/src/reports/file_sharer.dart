import 'dart:typed_data';
import 'dart:ui';

import 'package:share_plus/share_plus.dart';

/// Hands a finished file to the phone, where the person saves it or sends it on.
abstract interface class FileSharer {
  /// [origin] is where the button is: an iPad opens the panel next to it. Throws when the
  /// phone cannot open the file.
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin});
}

/// The phone's own share panel. The app asks for no storage permission.
class DeviceFileSharer implements FileSharer {
  const DeviceFileSharer();

  @override
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin}) =>
      SharePlus.instance.share(
        ShareParams(
          files: [XFile.fromData(bytes, mimeType: type, name: name)],
          fileNameOverrides: [name],
          sharePositionOrigin: origin,
        ),
      );
}
