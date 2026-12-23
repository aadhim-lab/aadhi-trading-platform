import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:local_auth/local_auth.dart';

/// Where the session's secrets rest on the device.
///
/// Only the platform's own protected store may hold a token: the Android Keystore or the
/// iPhone Keychain. Broker credentials are never sent to the device, so there is nothing
/// here for them.
abstract interface class SessionStore {
  Future<StoredSession?> read();
  Future<void> write(StoredSession session);
  Future<void> clear();
  Future<bool> readAppLock();
  Future<void> writeAppLock(bool enabled);
}

/// The two tokens of a session: the short-lived one sent with each request, and the
/// single-use one that renews it.
class StoredSession {
  const StoredSession({required this.access, required this.refresh});

  final String access;
  final String refresh;
}

class SecureSessionStore implements SessionStore {
  SecureSessionStore([FlutterSecureStorage? storage])
    : _storage =
          storage ??
          const FlutterSecureStorage(
            // Readable only on this device, and only after it has been unlocked once.
            // Never copied to another device or to a cloud backup.
            iOptions: IOSOptions(accessibility: KeychainAccessibility.first_unlock_this_device),
            // If the Keystore key is lost (restore to a new phone), start signed out.
            aOptions: AndroidOptions(resetOnError: true),
          );

  final FlutterSecureStorage _storage;
  static const _accessKey = 'session.access';
  static const _refreshKey = 'session.refresh';
  static const _appLockKey = 'settings.app_lock';

  @override
  Future<StoredSession?> read() async {
    final access = await _storage.read(key: _accessKey);
    final refresh = await _storage.read(key: _refreshKey);
    if (access == null || refresh == null || access.isEmpty || refresh.isEmpty) return null;
    return StoredSession(access: access, refresh: refresh);
  }

  @override
  Future<void> write(StoredSession session) async {
    // Refresh first: if the app dies between the two writes, the newer single-use token is kept.
    await _storage.write(key: _refreshKey, value: session.refresh);
    await _storage.write(key: _accessKey, value: session.access);
  }

  @override
  Future<void> clear() async {
    await _storage.delete(key: _accessKey);
    await _storage.delete(key: _refreshKey);
  }

  @override
  Future<bool> readAppLock() async => await _storage.read(key: _appLockKey) == 'on';

  @override
  Future<void> writeAppLock(bool enabled) =>
      enabled ? _storage.write(key: _appLockKey, value: 'on') : _storage.delete(key: _appLockKey);
}

/// Asks the phone to confirm it is the owner: fingerprint, face, or the device passcode.
abstract interface class DeviceAuth {
  Future<bool> isAvailable();
  Future<bool> confirmOwner(String reason);
}

class LocalDeviceAuth implements DeviceAuth {
  LocalDeviceAuth([LocalAuthentication? auth]) : _auth = auth ?? LocalAuthentication();

  final LocalAuthentication _auth;

  @override
  Future<bool> isAvailable() async {
    try {
      return await _auth.isDeviceSupported();
    } on Exception {
      return false;
    }
  }

  @override
  Future<bool> confirmOwner(String reason) async {
    try {
      return await _auth.authenticate(localizedReason: reason, persistAcrossBackgrounding: true);
    } on Exception {
      // Cancelled, locked out or no hardware: any failure means the owner was not confirmed.
      return false;
    }
  }
}
