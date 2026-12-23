// V3-04.11: native secure storage and biometrics. V3-04.13: tokens rest only in the
// Keystore or Keychain, and the device learns who is signed in from the server.
import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

void main() {
  test('with nothing stored the app starts signed out and calls nobody', () async {
    final t = buildSession();
    await t.session.restore();
    expect(t.session.status, SessionStatus.signedOut);
    expect(t.server.requests, isEmpty);
  });

  test('V3-04.13: a stored session is sent as a bearer token and the profile comes from the server', () async {
    final t = buildSession(storedToken: 'stored-session');
    await t.session.restore();
    expect(t.session.status, SessionStatus.signedIn);
    expect(t.server.requests.single.url.toString(), '$testBaseUrl/v1/me');
    expect(t.server.requests.single.headers['Authorization'], 'Bearer stored-session');
    expect(t.session.me!.tenant.name, 'Rao Family Office');
    expect(t.session.me!.liveTradingEnabled, isFalse);
  });

  test('V3-04.13: when the server ends the session the stored token is erased', () async {
    final t = buildSession(storedToken: 'expired-session');
    t.server.meStatus = 401;
    await t.session.restore();
    expect(t.session.status, SessionStatus.signedOut);
    expect(t.session.signedOutReason, SignedOutReason.sessionEnded);
    expect(t.store.accessToken, isNull);
  });

  test('a 401 on any later call signs out everywhere and stops sending the token', () async {
    final t = buildSession(storedToken: 'stored-session');
    await t.session.restore();
    t.session.reportFailure(const ApiFailure(kind: ApiFailureKind.unauthenticated, status: 401));
    await pumpEventQueue();
    expect(t.session.status, SessionStatus.signedOut);
    expect(t.store.accessToken, isNull);
    t.server.requests.clear();
    await expectLater(t.session.backend.accounts(), completes);
    expect(t.server.requests.single.headers.containsKey('Authorization'), isFalse);
  });

  test('being offline keeps the session and offers a retry instead of signing out', () async {
    final t = buildSession(storedToken: 'stored-session');
    t.server.offline = true;
    await t.session.restore();
    expect(t.session.status, SessionStatus.unreachable);
    expect(t.session.failure!.kind, ApiFailureKind.offline);
    expect(t.store.accessToken, 'stored-session');
    t.server.offline = false;
    await t.session.refresh();
    expect(t.session.status, SessionStatus.signedIn);
  });

  test('a server error is shown with its code and trace reference, never as signed out', () async {
    final t = buildSession(storedToken: 'stored-session');
    t.server.meStatus = 503;
    await t.session.restore();
    expect(t.session.status, SessionStatus.unreachable);
    expect(t.session.failure!.kind, ApiFailureKind.server);
    expect(t.session.failure!.code, 'INTERNAL');
    expect(t.session.failure!.traceId, 'trace-123');
  });

  test('signing in stores the token; a refused token is erased again', () async {
    final t = buildSession();
    await t.session.restore();
    await t.session.signInWithAccessToken('  fresh-session  ');
    expect(t.session.status, SessionStatus.signedIn);
    expect(t.store.accessToken, 'fresh-session');

    await t.session.signOut();
    expect(t.store.accessToken, isNull);
    expect(t.session.me, isNull);

    t.server.meStatus = 401;
    await t.session.signInWithAccessToken('wrong');
    expect(t.session.status, SessionStatus.signedOut);
    expect(t.session.signedOutReason, SignedOutReason.tokenRefused);
    expect(t.store.accessToken, isNull);
  });

  group('V3-04.11 app lock', () {
    test('a locked app shows nothing and asks the server nothing until the owner is confirmed', () async {
      final t = buildSession(storedToken: 'stored-session', appLock: true);
      await t.session.restore();
      expect(t.session.status, SessionStatus.locked);
      expect(t.server.requests, isEmpty);

      t.auth.ownerPresent = false;
      expect(await t.session.unlock('reason'), isFalse);
      expect(t.session.status, SessionStatus.locked);
      expect(t.server.requests, isEmpty);

      t.auth.ownerPresent = true;
      expect(await t.session.unlock('reason'), isTrue);
      expect(t.session.status, SessionStatus.signedIn);
    });

    test('the app locks again after a minute in the background, not after a glance away', () async {
      var now = DateTime.utc(2026, 12, 23, 10);
      final t = buildSession(storedToken: 'stored-session', appLock: true, clock: () => now);
      await t.session.restore();
      await t.session.unlock('reason');

      t.session.appLeftForeground();
      now = now.add(const Duration(seconds: 20));
      t.session.appReturnedToForeground();
      expect(t.session.status, SessionStatus.signedIn);

      t.session.appLeftForeground();
      now = now.add(const Duration(minutes: 1));
      t.session.appReturnedToForeground();
      expect(t.session.status, SessionStatus.locked);
    });

    test('turning the lock on or off needs the owner, and a phone without a screen lock cannot use it', () async {
      final t = buildSession(storedToken: 'stored-session');
      await t.session.restore();

      t.auth.ownerPresent = false;
      expect(await t.session.setAppLock(enabled: true, reason: 'r'), isFalse);
      expect(t.store.appLock, isFalse);

      t.auth.ownerPresent = true;
      expect(await t.session.setAppLock(enabled: true, reason: 'r'), isTrue);
      expect(t.store.appLock, isTrue);

      t.auth.ownerPresent = false;
      expect(await t.session.setAppLock(enabled: false, reason: 'r'), isFalse);
      expect(t.session.appLockEnabled, isTrue);

      final bare = buildSession(storedToken: 'stored-session');
      bare.auth.available = false;
      await bare.session.restore();
      expect(await bare.session.setAppLock(enabled: true, reason: 'r'), isFalse);
      expect(bare.auth.prompts, 0);
    });
  });
}
