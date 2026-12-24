import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import '../api/live_feed.dart';
import 'screen_counter.dart';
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
enum SignedOutReason { sessionEnded }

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
    LiveConnector? liveConnector,
    this.lockAfter = const Duration(minutes: 1),
  }) : _clock = clock ?? DateTime.now {
    live = LiveFeed(this, liveConnector);
    screens = ScreenCounter(this);
  }

  final SessionStore _store;
  final DeviceAuth _deviceAuth;
  final Backend _backend;
  final DateTime Function() _clock;

  /// Says when something changed on the server. Without a connector it stays silent.
  late final LiveFeed live;

  /// Counts which screens are opened, for a person who allowed it.
  late final ScreenCounter screens;

  /// Time in the background after which the app locks again.
  final Duration lockAfter;

  SessionStatus _status = SessionStatus.starting;
  api.Me? _me;
  ApiFailure? _failure;
  SignedOutReason? _signedOutReason;
  bool _appLock = false;
  String? _refresh;
  DateTime? _leftAt;

  SessionStatus get status => _status;
  api.Me? get me => _me;
  ApiFailure? get failure => _failure;
  SignedOutReason? get signedOutReason => _signedOutReason;
  bool get appLockEnabled => _appLock;
  Backend get backend => _backend;

  /// Call once when the app starts.
  Future<void> restore() async {
    _backend.onAccessExpired = _renewAccess;
    final stored = await _store.read();
    if (stored == null) {
      _set(SessionStatus.signedOut);
      return;
    }
    _refresh = stored.refresh;
    _backend.accessToken = stored.access;
    _appLock = await _store.readAppLock();
    if (_appLock) {
      _set(SessionStatus.locked);
      return;
    }
    await _loadProfile();
  }

  /// Starts a session from the tokens the control service issued at the end of sign-in.
  Future<void> begin(api.TokenPair tokens) async {
    await _adopt(tokens);
    await _loadProfile();
  }

  /// Revokes the session on the server, then forgets it here. The phone is signed out even
  /// when the server cannot be reached; the session then lapses on its own.
  Future<void> signOut() async {
    final refresh = _refresh;
    await _endSession(null);
    if (refresh != null) {
      try {
        await _backend.signOut(refresh);
      } on ApiFailure {
        // Nothing more to do from here.
      }
    }
  }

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

  /// Runs a call about one account. The access token lists the accounts it may act on, so an
  /// account opened after sign-in is refused until the token is renewed: when the server
  /// answers "forbidden" the token is renewed once and the call repeated.
  Future<T> forAccount<T>(Future<T> Function() call) async {
    try {
      return await call();
    } on ApiFailure catch (failure) {
      if (!failure.isForbidden || !await _backend.renewAccess()) rethrow;
      return call();
    }
  }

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

  Future<void> _adopt(api.TokenPair tokens) async {
    _refresh = tokens.refreshToken;
    _backend.accessToken = tokens.accessToken;
    await _store.write(StoredSession(access: tokens.accessToken, refresh: tokens.refreshToken));
  }

  /// Trades the single-use refresh token for a new pair. False means the access token
  /// could not be renewed; the session ends only when the server itself refuses.
  Future<bool> _renewAccess() async {
    final refresh = _refresh;
    if (refresh == null) return false;
    try {
      await _adopt(await _backend.refreshSession(refresh));
      return true;
    } on ApiFailure catch (failure) {
      if (failure.isUnauthenticated) return false;
      rethrow;
    }
  }

  Future<void> _loadProfile({bool quiet = false}) async {
    if (!quiet) _set(SessionStatus.loadingProfile);
    try {
      _me = await _backend.me();
      _failure = null;
      _signedOutReason = null;
      _set(SessionStatus.signedIn);
    } on ApiFailure catch (failure) {
      if (failure.isUnauthenticated) {
        await _endSession(SignedOutReason.sessionEnded);
      } else {
        _failure = failure;
        // Keep showing what we have if this was a background refresh.
        _set(quiet && _me != null ? SessionStatus.signedIn : SessionStatus.unreachable);
      }
    }
  }

  Future<void> _endSession(SignedOutReason? reason) async {
    _backend.accessToken = null;
    _refresh = null;
    _me = null;
    _failure = null;
    _signedOutReason = reason;
    _set(SessionStatus.signedOut);
    await _store.clear();
  }

  void _set(SessionStatus status) {
    _status = status;
    notifyListeners();
  }
}
