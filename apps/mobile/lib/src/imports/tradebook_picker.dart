import 'package:aadhi_contracts/api.dart' as api;
import 'package:file_selector/file_selector.dart';
import 'package:flutter/foundation.dart';

/// Why a chosen file cannot be sent. Checked on the phone only to save a wasted upload; the
/// server applies the same limits and has the last word.
enum FileProblem { wrongType, empty, tooLarge, unreadable }

/// A file the user chose. The object itself identifies the choice: picking again, even the
/// same file, is a new choice.
class PickedTradebook {
  PickedTradebook({required this.name, required this.bytes});

  /// The same limit the import service applies.
  static const maxBytes = 10 * 1024 * 1024;

  final String name;
  final Uint8List bytes;

  api.ImportSource? get source => sourceOf(name);

  static api.ImportSource? sourceOf(String name) {
    final lower = name.toLowerCase();
    if (lower.endsWith('.csv')) return api.ImportSource.ZERODHA_TRADEBOOK_CSV;
    if (lower.endsWith('.xlsx')) return api.ImportSource.ZERODHA_TRADEBOOK_XLSX;
    return null;
  }

  /// The same file as one of another broker, which is read with a choice of columns.
  api.ImportSource? get anyBrokerSource => source == null ? null : api.ImportSource.GENERIC_CSV;

  static FileProblem? problemWith({required String name, required int size}) {
    if (sourceOf(name) == null) return FileProblem.wrongType;
    if (size == 0) return FileProblem.empty;
    if (size > maxBytes) return FileProblem.tooLarge;
    return null;
  }
}

class PickFailure implements Exception {
  const PickFailure(this.problem);

  final FileProblem problem;
}

/// Lets the user choose a tradebook. Returns null when they change their mind, and throws
/// [PickFailure] when the file cannot be used.
abstract interface class TradebookPicker {
  Future<PickedTradebook?> pick();
}

/// The phone's own document picker. The app gets the one file the user chose and needs no
/// storage permission.
class DeviceTradebookPicker implements TradebookPicker {
  const DeviceTradebookPicker();

  // Android phones report a CSV under several types, so all of them are offered and the
  // file name decides.
  static const _types = XTypeGroup(
    label: 'Tradebook',
    extensions: ['csv', 'xlsx'],
    mimeTypes: [
      'text/csv',
      'text/comma-separated-values',
      'application/csv',
      'text/plain',
      'application/vnd.ms-excel',
      'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      'application/octet-stream',
    ],
    uniformTypeIdentifiers: ['public.comma-separated-values-text', 'org.openxmlformats.spreadsheetml.sheet'],
  );

  @override
  Future<PickedTradebook?> pick() async {
    try {
      final file = await openFile(acceptedTypeGroups: const [_types]);
      if (file == null) return null;
      // The size is checked before reading, so a huge file is never loaded into memory.
      final problem = PickedTradebook.problemWith(name: file.name, size: await file.length());
      if (problem != null) throw PickFailure(problem);
      return PickedTradebook(name: file.name, bytes: await file.readAsBytes());
    } on PickFailure {
      rethrow;
    } on Exception {
      throw const PickFailure(FileProblem.unreadable);
    }
  }
}
