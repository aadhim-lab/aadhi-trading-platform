import 'dart:typed_data';

import 'package:material_ui/material_ui.dart';
import 'package:share_plus/share_plus.dart';

/// Hands a finished file to the phone, where the person saves it or sends it on.
abstract interface class FileSharer {
  /// [origin] is where the button is: an iPad opens the panel next to it. Throws when the
  /// phone cannot open the file.
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin});
}

/// Gives every screen the way to hand on a file, without passing it through each constructor.
class FileSharerScope extends InheritedWidget {
  const FileSharerScope({super.key, required this.sharer, required super.child});

  final FileSharer sharer;

  /// Hands over a file for the button at [button]. Ask before waiting for the file: afterwards
  /// the button may be gone.
  static Future<void> Function({required String name, required String type, required Uint8List bytes}) from(
    BuildContext button,
  ) {
    final sharer = button.dependOnInheritedWidgetOfExactType<FileSharerScope>()!.sharer;
    final box = button.findRenderObject() as RenderBox?;
    final origin = box == null ? null : box.localToGlobal(Offset.zero) & box.size;
    return ({required name, required type, required bytes}) =>
        sharer.share(name: name, type: type, bytes: bytes, origin: origin);
  }

  @override
  bool updateShouldNotify(FileSharerScope oldWidget) => oldWidget.sharer != sharer;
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
