import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import 'stores.dart';

enum SessionStatus {
  /// Reading the stored session.
  starting,
  signedOut,

  /// A session exists but the owner has not been confirmed.
  locked,
  loadingProfile,
  signedIn,

  /// A session exists but the server could not be asked who it belongs to.
  unreachable,
}

/// Why the app returned to the sign-in screen, when it was not the user's choice.
enum SignedOutReason { sessionEnded, tokenRefused }

/// Who is signed in on this device, and whether the app is locked.
///
/// The user, tenant, roles and what is switched on all come from the server (`GET /v1/me`).
/// The app never reads them out of the token and never decides them itself.
class SessionController extends ChangeNotifier {
  SessionController({
    required this._store,
    required this._deviceAuth,
    required this._backend,
    DateTime Function()? clock,
    this.lockAfter = const Duration(minutes: 1),
  }) : _clock = clock ?? DateTime.now;

  final SessionStore _store;
  final DeviceAuth _deviceAuth;
  final Backend _backend;
  final DateTime Function() _clock;

  /// Time in the background after which the app locks again.
  final Duration lockAfter;

  SessionStatus _status = SessionStatus.starting;
  api.Me? _me;
  ApiFailure? _failure;
  SignedOutReason? _signedOutReason;
  bool _appLock = false;
  DateTime? _leftAt;

  SessionStatus get status => _status;
  api.Me? get me => _me;
  ApiFailure? get failure => _failure;
  SignedOutReason? get signedOutReason => _signedOutReason;
  bool get appLockEnabled => _appLock;
  Backend get backend => _backend;

  /// Call once when the app starts.
  Future<void> restore() async {
    final token = await _store.readAccessToken();
    if (token == null || token.isEmpty) {
      _set(SessionStatus.signedOut);
      return;
    }
    _backend.accessToken = token;
    _appLock = await _store.readAppLock();
    if (_appLock) {
      _set(SessionStatus.locked);
      return;
    }
    await _loadProfile();
  }

  /// Starts a session from an access token issued by the control service.
  Future<void> signInWithAccessToken(String token) async {
    final trimmed = token.trim();
    if (trimmed.isEmpty) return;
    _backend.accessToken = trimmed;
    await _store.writeAccessToken(trimmed);
    await _loadProfile(refused: SignedOutReason.tokenRefused);
  }

  Future<void> signOut() => _endSession(null);

  /// Confirms the owner and opens a locked session.
  Future<bool> unlock(String reason) async {
    if (_status != SessionStatus.locked) return true;
    if (!await _deviceAuth.confirmOwner(reason)) return false;
    if (_me == null) {
      await _loadProfile();
    } else {
      _set(SessionStatus.signedIn);
    }
    return true;
  }

  /// Asks the server again who is signed in and what is switched on.
  Future<void> refresh() => _loadProfile(quiet: _status == SessionStatus.signedIn);

  /// Screens report failures of their own calls here, so an ended session signs out everywhere.
  void reportFailure(ApiFailure failure) {
    if (failure.isUnauthenticated && _status != SessionStatus.signedOut) {
      _endSession(SignedOutReason.sessionEnded);
    }
  }

  Future<bool> canUseAppLock() => _deviceAuth.isAvailable();

  /// Turning the lock on or off itself needs the owner.
  Future<bool> setAppLock({required bool enabled, required String reason}) async {
    if (enabled == _appLock) return true;
    if (!await _deviceAuth.isAvailable()) return false;
    if (!await _deviceAuth.confirmOwner(reason)) return false;
    await _store.writeAppLock(enabled);
    _appLock = enabled;
    notifyListeners();
    return true;
  }

  void appLeftForeground() => _leftAt ??= _clock();

  void appReturnedToForeground() {
    final leftAt = _leftAt;
    _leftAt = null;
    if (leftAt == null || !_appLock || _status != SessionStatus.signedIn) return;
    if (_clock().difference(leftAt) >= lockAfter) _set(SessionStatus.locked);
  }

  Future<void> _loadProfile({bool quiet = false, SignedOutReason refused = SignedOutReason.sessionEnded}) async {
    if (!quiet) _set(SessionStatus.loadingProfile);
    try {
      _me = await _backend.me();
      _failure = null;
      _signedOutReason = null;
      _set(SessionStatus.signedIn);
    } on ApiFailure catch (failure) {
      if (failure.isUnauthenticated) {
        await _endSession(refused);
      } else {
        _failure = failure;
        // Keep showing what we have if this was a background refresh.
        _set(quiet && _me != null ? SessionStatus.signedIn : SessionStatus.unreachable);
      }
    }
  }

  Future<void> _endSession(SignedOutReason? reason) async {
    _backend.accessToken = null;
    _me = null;
    _failure = null;
    _signedOutReason = reason;
    _set(SessionStatus.signedOut);
    await _store.clearAccessToken();
  }

  void _set(SessionStatus status) {
    _status = status;
    notifyListeners();
  }
}
