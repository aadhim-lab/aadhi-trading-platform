// V3-04.11: native secure storage and biometrics. V3-04.13: tokens rest only in the
// Keystore or Keychain, and the device learns who is signed in from the server.
// V3-06.01: sessions are renewed with single-use refresh tokens and can be revoked.
import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/session/sign_in_flow.dart';
import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

void main() {
  // These names are on every phone that has the app. A new version that looks elsewhere would
  // sign everybody out and drop their app lock.
  test('V3-04.13: what an older version of the app stored is found after an upgrade', () async {
    TestWidgetsFlutterBinding.ensureInitialized();
    FlutterSecureStorage.setMockInitialValues({
      'session.access': 'access-1',
      'session.refresh': 'refresh-1',
      'settings.app_lock': 'on',
    });
    final store = SecureSessionStore();
    final kept = await store.read();
    expect((kept?.access, kept?.refresh), ('access-1', 'refresh-1'));
    expect(await store.readAppLock(), isTrue);
  });

  test('with nothing stored the app starts signed out and calls nobody', () async {
    final t = buildSession();
    await t.session.restore();
    expect(t.session.status, SessionStatus.signedOut);
    expect(t.server.requests, isEmpty);
  });

  test('V3-04.13: a stored session is sent as a bearer token and the profile comes from the server', () async {
    final t = buildSession(signedIn: true);
    await t.session.restore();
    expect(t.session.status, SessionStatus.signedIn);
    expect(t.server.requests.single.url.toString(), '$testBaseUrl/v1/me');
    expect(t.server.requests.single.headers['Authorization'], 'Bearer access-1');
    expect(t.session.me!.tenant.name, 'Rao Family Office');
    expect(t.session.me!.liveTradingEnabled, isFalse);
  });

  group('V3-06.01 session renewal', () {
    test('an expired access token is renewed once and the call repeated; the new pair is stored', () async {
      final t = buildSession(signedIn: true);
      t.server.expireAccess();
      await t.session.restore();
      expect(t.session.status, SessionStatus.signedIn);
      expect(t.server.calls('/v1/auth/refresh'), hasLength(1));
      expect(t.server.calls('/v1/me'), hasLength(2));
      expect(t.store.session!.access, 'access-2');
      expect(t.store.session!.refresh, 'refresh-2');
    });

    test('calls that expire together share one renewal, because a refresh token works once', () async {
      final t = buildSession(signedIn: true);
      await t.session.restore();
      t.server.expireAccess();
      final results = await Future.wait([
        t.session.backend.accounts(),
        t.session.backend.accounts(),
        t.session.backend.me(),
      ]);
      expect(results, hasLength(3));
      expect(t.server.calls('/v1/auth/refresh'), hasLength(1));
      expect(t.session.status, SessionStatus.signedIn);
    });

    test(
      'an expired token and a new account at the same moment still cause one renewal, not a revoked session',
      () async {
        final t = buildSession(signedIn: true);
        await t.session.restore();
        t.server.tokensWithoutAccount.add('access-1');
        const account = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
        final results = await Future.wait([
          t.session.forAccount(() => t.session.backend.portfolio(account)),
          t.session.forAccount(() => t.session.backend.positions(account)),
          t.session.backend.renewAccess(),
        ]);
        expect(results, hasLength(3));
        expect(t.server.calls('/v1/auth/refresh'), hasLength(1));
        expect(t.server.validAccess, 'access-2');
        expect(t.store.session!.refresh, 'refresh-2');
      },
    );

    test('V3-04.13: when the server refuses the refresh token the session is erased', () async {
      final t = buildSession(signedIn: true);
      t.server.expireAccess();
      t.server.validRefresh = 'revoked-elsewhere';
      await t.session.restore();
      expect(t.session.status, SessionStatus.signedOut);
      expect(t.session.signedOutReason, SignedOutReason.sessionEnded);
      expect(t.store.session, isNull);
    });

    test('a 401 that renewal cannot cure, on any screen, signs out everywhere', () async {
      final t = buildSession(signedIn: true);
      await t.session.restore();
      t.server.expireAccess();
      t.server.validRefresh = 'revoked-elsewhere';
      await expectLater(
        t.session.backend.accounts(),
        throwsA(isA<ApiFailure>().having((f) => f.isUnauthenticated, 'unauthenticated', isTrue)),
      );
      t.session.reportFailure(const ApiFailure(kind: ApiFailureKind.unauthenticated, status: 401));
      await pumpEventQueue();
      expect(t.session.status, SessionStatus.signedOut);
      expect(t.store.session, isNull);
    });
  });

  test('being offline keeps the session and offers a retry instead of signing out', () async {
    final t = buildSession(signedIn: true);
    t.server.offline = true;
    await t.session.restore();
    expect(t.session.status, SessionStatus.unreachable);
    expect(t.session.failure!.kind, ApiFailureKind.offline);
    expect(t.store.session, isNotNull);
    t.server.offline = false;
    await t.session.refresh();
    expect(t.session.status, SessionStatus.signedIn);
  });

  test('a server error is shown with its code and trace reference, never as signed out', () async {
    final t = buildSession(signedIn: true);
    t.server.meStatus = 503;
    await t.session.restore();
    expect(t.session.status, SessionStatus.unreachable);
    expect(t.session.failure!.kind, ApiFailureKind.server);
    expect(t.session.failure!.code, 'INTERNAL');
    expect(t.session.failure!.traceId, 'trace-123');
  });

  group('V3-15.01 sign-in', () {
    test('the password step yields no API token; only the second factor does', () async {
      final t = buildSession();
      await t.session.restore();
      final flow = SignInFlow(session: t.session, deviceName: 'Test phone');
      await flow.submitCredentials(email: ' ${FakeServer.email} ', password: FakeServer.password);
      expect(flow.step, SignInStep.code);
      expect(t.store.session, isNull);
      expect(t.session.status, SessionStatus.signedOut);
      expect(t.server.calls('/v1/auth/sign-in').single.body, contains('"device_name":"Test phone"'));
      expect(t.server.requests.every((r) => !r.headers.containsKey('Authorization')), isTrue);

      await flow.submitCode('000000');
      expect(flow.failure!.detail, 'That code is not correct.');
      expect(t.session.status, SessionStatus.signedOut);

      await flow.submitCode(FakeServer.totpCode);
      expect(t.session.status, SessionStatus.signedIn);
      expect(t.store.session!.access, t.server.validAccess);
    });

    test('a wrong password is a sign-in error, not an ended session', () async {
      final t = buildSession();
      await t.session.restore();
      final flow = SignInFlow(session: t.session, deviceName: 'Test phone');
      await flow.submitCredentials(email: FakeServer.email, password: 'nope');
      expect(flow.step, SignInStep.credentials);
      expect(flow.failure!.detail, 'Email or password is not correct.');
      expect(t.session.signedOutReason, isNull);
    });

    test('sign out revokes the session on the server even though the phone forgets it first', () async {
      final t = buildSession(signedIn: true);
      await t.session.restore();
      await t.session.signOut();
      expect(t.store.session, isNull);
      expect(t.session.me, isNull);
      expect(t.server.revoked, ['refresh-1']);
    });

    test('sign out works offline: the phone is signed out regardless', () async {
      final t = buildSession(signedIn: true);
      await t.session.restore();
      t.server.offline = true;
      await t.session.signOut();
      expect(t.session.status, SessionStatus.signedOut);
      expect(t.store.session, isNull);
    });
  });

  group('V3-04.11 app lock', () {
    test('a locked app shows nothing and asks the server nothing until the owner is confirmed', () async {
      final t = buildSession(signedIn: true, appLock: true);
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
      final t = buildSession(signedIn: true, appLock: true, clock: () => now);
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
      final t = buildSession(signedIn: true);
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

      final bare = buildSession(signedIn: true);
      bare.auth.available = false;
      await bare.session.restore();
      expect(await bare.session.setAppLock(enabled: true, reason: 'r'), isFalse);
      expect(bare.auth.prompts, 0);
    });
  });
}
