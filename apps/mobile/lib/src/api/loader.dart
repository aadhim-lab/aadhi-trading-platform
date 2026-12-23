import 'package:flutter/foundation.dart';

import '../session/session_controller.dart';
import 'backend.dart';

/// One answer from the server that a screen shows and can read again.
///
/// A failed refresh keeps the last answer and reports the failure next to it, so one part of
/// a screen failing never blanks the others, and an old answer is never passed off as new.
class Loader<T> extends ChangeNotifier {
  Loader(this.session, this._read);

  final SessionController session;
  final Future<T> Function() _read;

  (T,)? _value;
  ApiFailure? _failure;
  DateTime? _readAt;
  bool _loading = false;
  int _generation = 0;
  bool _disposed = false;

  /// The last answer, wrapped so that "the answer is null" differs from "no answer yet".
  (T,)? get value => _value;
  ApiFailure? get failure => _failure;
  DateTime? get readAt => _readAt;
  bool get loading => _loading;

  Future<void> load() async {
    final generation = ++_generation;
    _loading = true;
    _notify();
    try {
      final value = await _read();
      if (generation != _generation) return;
      _value = (value,);
      _readAt = DateTime.now();
      _failure = null;
    } on ApiFailure catch (failure) {
      session.reportFailure(failure);
      if (generation != _generation) return;
      _failure = failure;
    }
    _loading = false;
    _notify();
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}

/// Sends one change at a time and keeps its idempotency key until it succeeds.
class Submission extends ChangeNotifier {
  Submission(this.session);

  final SessionController session;
  final Map<Object, String> _keys = {};
  ApiFailure? _failure;
  bool _busy = false;
  bool _disposed = false;

  ApiFailure? get failure => _failure;
  bool get busy => _busy;

  /// [intent] identifies what is being asked. The same intent repeats the same key, so it
  /// takes effect once; a changed form is a new intent with a new key.
  Future<T?> send<T>(Object intent, Future<T> Function(String key) request) async {
    if (_busy) return null;
    _busy = true;
    _failure = null;
    _notify();
    try {
      final result = await session.forAccount(() => request(_keys.putIfAbsent(intent, Backend.newIdempotencyKey)));
      _keys.remove(intent);
      return result;
    } on ApiFailure catch (failure) {
      _failure = failure;
      session.reportFailure(failure);
      return null;
    } finally {
      _busy = false;
      _notify();
    }
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
