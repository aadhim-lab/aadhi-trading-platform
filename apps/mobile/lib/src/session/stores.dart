import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:local_auth/local_auth.dart';

/// Where the session's secrets rest on the device.
///
/// Only the platform's own protected store may hold a token: the Android Keystore or the
/// iPhone Keychain. Broker credentials are never sent to the device, so there is nothing
/// here for them.
abstract interface class SessionStore {
  Future<String?> readAccessToken();
  Future<void> writeAccessToken(String value);
  Future<void> clearAccessToken();
  Future<bool> readAppLock();
  Future<void> writeAppLock(bool enabled);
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
  static const _appLockKey = 'settings.app_lock';

  @override
  Future<String?> readAccessToken() => _storage.read(key: _accessKey);

  @override
  Future<void> writeAccessToken(String value) => _storage.write(key: _accessKey, value: value);

  @override
  Future<void> clearAccessToken() => _storage.delete(key: _accessKey);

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
