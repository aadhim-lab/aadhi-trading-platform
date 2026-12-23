import 'dart:convert';
import 'dart:io';

import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/brand/brand.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

/// The real brand file, so the tests fail if the app and packages/brand ever disagree.
Brand loadBrand() =>
    Brand.fromJson(jsonDecode(File('../../packages/brand/brand.json').readAsStringSync()) as Map<String, dynamic>);

class MemorySessionStore implements SessionStore {
  MemorySessionStore({this.session, this.appLock = false});

  StoredSession? session;
  bool appLock;

  @override
  Future<StoredSession?> read() async => session;
  @override
  Future<void> write(StoredSession session) async => this.session = session;
  @override
  Future<void> clear() async => session = null;
  @override
  Future<bool> readAppLock() async => appLock;
  @override
  Future<void> writeAppLock(bool enabled) async => appLock = enabled;
}

class FakeDeviceAuth implements DeviceAuth {
  FakeDeviceAuth({this.available = true, this.ownerPresent = true});

  bool available;
  bool ownerPresent;
  int prompts = 0;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<bool> confirmOwner(String reason) async {
    prompts++;
    return ownerPresent;
  }
}

/// A stand-in control service that behaves as the contract and the real service do:
/// password, then a second factor, single-use refresh tokens, 401 for anything refused.
class FakeServer {
  final requests = <http.Request>[];
  int meStatus = 200;
  bool offline = false;
  Map<String, dynamic> me = meJson();
  List<Map<String, dynamic>> accounts = [accountJson()];
  List<Map<String, dynamic>> instruments = [instrumentJson()];
  List<Map<String, dynamic>> quotes = [quoteJson()];

  static const email = 'asha@example.test';
  static const password = 'correct horse battery';
  static const totpCode = '123456';
  static const recoveryCode = 'rc-aaaa-bbbb';
  bool enrolled = true;

  /// The access token the server currently accepts, and the refresh token that renews it.
  String validAccess = 'access-1';
  String validRefresh = 'refresh-1';
  int _issued = 1;
  final revoked = <String>[];

  List<http.Request> calls(String path) => requests.where((r) => r.url.path.endsWith(path)).toList();

  /// Makes the current access token stop working, as time does.
  void expireAccess() => validAccess = 'none';

  Map<String, dynamic> _issue() {
    _issued++;
    validAccess = 'access-$_issued';
    validRefresh = 'refresh-$_issued';
    return {
      'access_token': validAccess,
      'token_type': 'Bearer',
      'expires_in': 600,
      'refresh_token': validRefresh,
      'refresh_expires_in': 86400,
      'session_id': 'ses_01jg2m4t6y8a0c2e4g6j8m0p2r',
    };
  }

  http.Client get client => MockClient((request) async {
    requests.add(request);
    if (offline) throw http.ClientException('no route to host');
    final path = request.url.path.replaceFirst('/api', '');
    final body = request.body.isEmpty ? <String, dynamic>{} : jsonDecode(request.body) as Map<String, dynamic>;
    final authorised = request.headers['Authorization'] == 'Bearer $validAccess';
    switch (path) {
      case '/v1/auth/sign-in':
        if (body['email'] != email || body['password'] != password) {
          return _problem(401, detail: 'Email or password is not correct.');
        }
        return _json(200, {
          'status': enrolled ? 'MFA_REQUIRED' : 'MFA_ENROLMENT_REQUIRED',
          'mfa_token': 'mfa-step-token',
          'mfa_token_expires_in': 300,
          'methods': enrolled ? ['TOTP', 'RECOVERY_CODE'] : ['TOTP'],
        });
      case '/v1/auth/mfa/verify':
        final ok = body['code'] == totpCode || body['recovery_code'] == recoveryCode;
        if (body['mfa_token'] != 'mfa-step-token' || !ok) return _problem(401, detail: 'That code is not correct.');
        return _json(200, _issue());
      case '/v1/auth/mfa/totp':
        return _json(200, {
          'secret': 'JBSWY3DPEHPK3PXP',
          'otpauth_uri': 'otpauth://totp/test?secret=JBSWY3DPEHPK3PXP',
          'digits': 6,
          'period_seconds': 30,
        });
      case '/v1/auth/mfa/totp/confirm':
        if (body['code'] != totpCode) return _problem(401, detail: 'That code is not correct.');
        enrolled = true;
        return _json(200, {
          'tokens': _issue(),
          'recovery_codes': ['rc-aaaa-bbbb', 'rc-cccc-dddd'],
        });
      case '/v1/auth/refresh':
        if (body['refresh_token'] != validRefresh) return _problem(401);
        return _json(200, _issue());
      case '/v1/auth/sign-out':
        revoked.add(body['refresh_token'] as String);
        return http.Response('', 204);
      case '/v1/me':
        if (!authorised) return _problem(401);
        return meStatus == 200 ? _json(200, me) : _problem(meStatus);
      case '/v1/accounts':
        if (!authorised) return _problem(401);
        return _json(200, {'items': accounts, 'next_cursor': null});
      case '/v1/markets/instruments':
        if (!authorised) return _problem(401);
        final q = (request.url.queryParameters['q'] ?? '').toLowerCase();
        return _json(200, {
          'items': [
            for (final i in instruments)
              if ('${i['symbol']} ${i['name']}'.toLowerCase().contains(q)) i,
          ],
          'next_cursor': null,
        });
      case '/v1/markets/quotes':
        if (!authorised) return _problem(401);
        final ids = request.url.queryParameters['instrument_ids']!.split(',');
        return _json(200, {
          'items': [
            for (final quote in quotes)
              if (ids.contains(quote['instrument_id'])) quote,
          ],
        });
    }
    if (path.startsWith('/v1/markets/instruments/')) {
      if (!authorised) return _problem(401);
      final found = instruments.where((i) => path.endsWith(i['instrument_id'] as String));
      return found.isEmpty ? _problem(404) : _json(200, found.first);
    }
    return _problem(404);
  });

  static http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  static http.Response _problem(int status, {String? detail}) => http.Response(
    jsonEncode({
      'type': 'about:blank',
      'title': status == 401 ? 'Sign in again' : 'Request failed',
      'status': status,
      'detail': ?detail,
      'code': status == 401 ? 'UNAUTHENTICATED' : 'INTERNAL',
      'trace_id': 'trace-123',
    }),
    status,
    headers: {'content-type': 'application/problem+json'},
  );
}

const testBaseUrl = 'https://api.test/api';

({SessionController session, FakeServer server, MemorySessionStore store, FakeDeviceAuth auth}) buildSession({
  bool signedIn = false,
  bool appLock = false,
  DateTime Function()? clock,
}) {
  final server = FakeServer();
  final store = MemorySessionStore(
    session: signedIn ? StoredSession(access: server.validAccess, refresh: server.validRefresh) : null,
    appLock: appLock,
  );
  final auth = FakeDeviceAuth();
  final session = SessionController(
    store: store,
    deviceAuth: auth,
    backend: Backend(baseUrl: testBaseUrl, httpClient: server.client),
    clock: clock,
  );
  return (session: session, server: server, store: store, auth: auth);
}

Map<String, dynamic> meJson({bool liveTradingEnabled = false}) => {
  'user': {
    'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'display_name': 'Asha Rao',
    'email': 'asha@example.test',
    'mfa_enrolled': true,
  },
  'tenant': {
    'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'name': 'Rao Family Office',
    'kind': 'ORGANIZATION',
    'created_at': '2026-12-23T00:00:00Z',
  },
  'membership': {
    'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'roles': ['RETAIL_TRADER', 'RISK_OFFICER'],
  },
  'mode_ceiling': 'PAPER',
  'live_trading_enabled': liveTradingEnabled,
  'surfaces': [
    {'surface': 'paper_trading', 'enabled': true},
    {'surface': 'live_trading', 'enabled': false, 'reason_code': 'LIVE_TRADING_DISABLED'},
  ],
};

Map<String, dynamic> accountJson({String name = 'Practice account'}) => {
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'name': name,
  'kind': 'PAPER',
  'broker': null,
  'base_currency': 'INR',
  'mode': 'PAPER',
  'simulated': true,
  'status': 'ACTIVE',
  'created_at': '2026-12-23T00:00:00Z',
};

const relianceId = 'ins_01jg2m4t6y8a0c2e4g6j8m0p2r';
const bitcoinId = 'ins_01jg2m4t6y8a0c2e4g6j8m0p2s';

Map<String, dynamic> instrumentJson({
  String id = relianceId,
  String symbol = 'RELIANCE',
  String name = 'Reliance Industries',
  String venue = 'NSE',
  String assetClass = 'EQUITY',
  String tickSize = '0.05',
}) => {
  'instrument_id': id,
  'symbol': symbol,
  'name': name,
  'venue': venue,
  'asset_class': assetClass,
  'quote_currency': 'INR',
  'tick_size': tickSize,
  'lot_size': '1',
  'min_quantity': '1',
  'calendar': 'XNSE',
  'status': 'ACTIVE',
  'data_source': 'SYNTHETIC',
};

Map<String, dynamic> quoteJson({String id = relianceId, String? last = '2456.70', bool stale = false}) => {
  'instrument_id': id,
  'bid': '2456.65',
  'ask': '2456.75',
  'last': last,
  'volume': '1204500',
  'currency': 'INR',
  'as_of': '2026-12-23T10:15:00Z',
  'received_at': '2026-12-23T10:15:00Z',
  'stale': stale,
  'data_source': 'SYNTHETIC',
  'sequence': 42,
};
