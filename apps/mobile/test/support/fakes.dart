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
  MemorySessionStore({this.accessToken, this.appLock = false});

  String? accessToken;
  bool appLock;

  @override
  Future<String?> readAccessToken() async => accessToken;
  @override
  Future<void> writeAccessToken(String value) async => accessToken = value;
  @override
  Future<void> clearAccessToken() async => accessToken = null;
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

/// A stand-in server that answers with what the contract promises.
class FakeServer {
  final requests = <http.Request>[];
  int meStatus = 200;
  bool offline = false;
  Map<String, dynamic> me = meJson();
  List<Map<String, dynamic>> accounts = [accountJson()];

  http.Client get client => MockClient((request) async {
    requests.add(request);
    if (offline) throw http.ClientException('no route to host');
    if (request.url.path.endsWith('/v1/me')) {
      return meStatus == 200 ? _json(200, me) : _problem(meStatus);
    }
    if (request.url.path.endsWith('/v1/accounts')) {
      return _json(200, {'items': accounts, 'next_cursor': null});
    }
    return _problem(404);
  });

  static http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  static http.Response _problem(int status) => http.Response(
    jsonEncode({
      'type': 'about:blank',
      'title': status == 401 ? 'Sign in again' : 'Request failed',
      'status': status,
      'code': status == 401 ? 'UNAUTHENTICATED' : 'INTERNAL',
      'trace_id': 'trace-123',
    }),
    status,
    headers: {'content-type': 'application/problem+json'},
  );
}

const testBaseUrl = 'https://api.test/api';

({SessionController session, FakeServer server, MemorySessionStore store, FakeDeviceAuth auth}) buildSession({
  String? storedToken,
  bool appLock = false,
  DateTime Function()? clock,
}) {
  final server = FakeServer();
  final store = MemorySessionStore(accessToken: storedToken, appLock: appLock);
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
