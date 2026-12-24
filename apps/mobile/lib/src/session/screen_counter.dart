import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import 'session_controller.dart';

/// Counts which screens a person opens, only while they allow it.
///
/// All it can send is a name from the contract's closed list of screens. Nothing is sent before
/// the server has said this person allowed it. A count that does not arrive is dropped: it is
/// never kept for later, sent again or shown as a problem.
class ScreenCounter extends ChangeNotifier {
  ScreenCounter(this._session) {
    _session.addListener(_follow);
  }

  final SessionController _session;

  /// The person's last answer on its way to the server, and why it was not taken.
  late final change = Submission(_session);

  api.ProductAnalytics? _choice;
  ApiFailure? _failure;
  Future<void>? _reading;
  String? _person;
  bool _counting = false;
  int _generation = 0;

  /// What this person chose, with the notice to show. Null until the server has said.
  api.ProductAnalytics? get choice => _choice;

  /// Why the choice could not be read.
  ApiFailure? get failure => _failure;

  void _follow() {
    final person = _session.me?.user.userId;
    if (person == _person) return;
    _person = person;
    _generation++;
    _accept(null);
    if (person != null) load();
  }

  Future<void> load() => _reading = _read(++_generation);

  Future<void> _read(int generation) async {
    api.ProductAnalytics? choice;
    ApiFailure? failure;
    try {
      choice = await _session.backend.productAnalytics();
    } on ApiFailure catch (problem) {
      failure = problem;
    }
    if (generation == _generation) _accept(choice, failure);
  }

  void _accept(api.ProductAnalytics? choice, [ApiFailure? failure]) {
    _choice = choice;
    _failure = failure;
    _counting = choice?.allowed ?? false;
    notifyListeners();
  }

  /// Answers the notice that is shown. A no stops the counting here at once, whatever becomes of
  /// the request. When the answer is not taken, the choice and the notice are read again.
  Future<void> choose({required bool allowed}) async {
    final shown = _choice;
    if (shown == null || change.busy) return;
    final generation = ++_generation;
    _counting = false;
    // Every answer is a new request: repeating an earlier one would only return its old result.
    final taken = await change.send(
      Object(),
      (key) => _session.backend.setProductAnalytics(allowed: allowed, noticeVersion: shown.noticeVersion, key: key),
    );
    if (generation != _generation) return;
    taken == null ? await load() : _accept(taken);
  }

  /// Say that this screen was opened. Safe to call whatever the person chose.
  Future<void> opened(api.ProductScreen screen) async {
    final person = _person;
    await _reading;
    if (!_counting || person != _person) return;
    try {
      await _session.backend.recordScreen(
        defaultTargetPlatform == TargetPlatform.iOS ? api.ProductClient.IOS : api.ProductClient.ANDROID,
        screen,
      );
    } on Exception {
      // Dropped on purpose.
    }
  }
}
