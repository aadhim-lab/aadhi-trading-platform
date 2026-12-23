import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:http/http.dart' as http;

/// Why a call to the backend failed, in a form a screen can show.
///
/// Screens switch on [code] (the contract's stable error code), never on the text.
class ApiFailure implements Exception {
  const ApiFailure({required this.kind, this.status, this.code, this.title, this.detail, this.traceId});

  final ApiFailureKind kind;
  final int? status;
  final String? code;
  final String? title;
  final String? detail;

  /// Quote this to support; it finds the request in the server logs.
  final String? traceId;

  bool get isUnauthenticated => kind == ApiFailureKind.unauthenticated;
  bool get isForbidden => code == 'FORBIDDEN';

  @override
  String toString() => 'ApiFailure($kind, status: $status, code: $code, trace: $traceId)';
}

enum ApiFailureKind { offline, unauthenticated, rejected, server, unexpected }

/// The one way the app talks to the backend: the client generated from the contract, with
/// the access token attached and every failure turned into an [ApiFailure].
///
/// The app holds no trading logic. It sends requests and shows what the server decided.
class Backend {
  Backend({required String baseUrl, http.Client? httpClient, this.timeout = const Duration(seconds: 20)})
    : _bearer = api.HttpBearerAuth() {
    _bearer.accessToken = () => _accessToken ?? '';
    _client = api.ApiClient(basePath: baseUrl, authentication: _bearer);
    if (httpClient != null) _client.client = httpClient;
    _client.addDefaultHeader('Accept', 'application/json, application/problem+json');
    _control = api.ControlApi(_client);
    _data = api.DataApi(_client);
    _ledger = api.LedgerApi(_client);
    _ingress = api.IngressApi(_client);
  }

  final api.HttpBearerAuth _bearer;
  late final api.ApiClient _client;
  late final api.ControlApi _control;
  late final api.DataApi _data;
  late final api.LedgerApi _ledger;
  late final api.IngressApi _ingress;
  final Duration timeout;

  /// A 10 MB file on a slow connection needs longer than an ordinary call.
  static const uploadTimeout = Duration(minutes: 2);
  String? _accessToken;

  String get baseUrl => _client.basePath;

  /// Held in memory only. The session keeps the stored copy in the Keystore or Keychain.
  set accessToken(String? value) => _accessToken = value;

  /// Called when the server answers 401 to a signed-in call. Returns true when it obtained
  /// a new access token, and the call is then sent once more.
  Future<bool> Function()? onAccessExpired;
  Future<bool>? _renewal;

  // Sign-in. None of these send the access token, and a 401 from them means "wrong
  // password or code", never "session ended".

  Future<api.SignInResult> signIn({required String email, required String password, required String deviceName}) =>
      _call(() => _control.signIn(api.SignInRequest(email: email, password: password, deviceName: deviceName)));

  Future<api.TokenPair> verifyMfa({required String mfaToken, String? code, String? recoveryCode}) =>
      _call(() => _control.verifyMfa(api.MfaVerify(mfaToken: mfaToken, code: code, recoveryCode: recoveryCode)));

  Future<api.TotpEnrolment> startTotpEnrolment(String mfaToken) =>
      _call(() => _control.startTotpEnrolment(api.TotpEnrolmentStart(mfaToken: mfaToken)));

  Future<api.TotpEnrolmentResult> confirmTotpEnrolment({required String mfaToken, required String code}) =>
      _call(() => _control.confirmTotpEnrolment(api.TotpEnrolmentConfirm(mfaToken: mfaToken, code: code)));

  Future<api.TokenPair> refreshSession(String refreshToken) =>
      _call(() => _control.refreshSession(api.RefreshRequest(refreshToken: refreshToken)));

  Future<void> signOut(String refreshToken) async {
    await _call<bool>(() async {
      await _control.signOut(api.RefreshRequest(refreshToken: refreshToken));
      return true;
    });
  }

  // Signed-in calls.

  Future<api.Me> me() => _signedIn(() => _control.getMe());

  Future<api.AccountPage> accounts({String? cursor}) => _signedIn(() => _control.listAccounts(cursor: cursor));

  /// Every account the caller may see, across pages.
  Future<List<api.Account>> allAccounts() async {
    final all = <api.Account>[];
    String? cursor;
    do {
      final page = await accounts(cursor: cursor);
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  // Changes. Each takes an idempotency key the caller keeps for as long as it is trying to
  // do the same thing, so a repeat after a lost answer returns the first result.

  Future<api.Account> createImportedAccount({required String name, required String key}) => _signedIn(
    () => _control.createAccount(
      key,
      api.AccountCreate(name: name, kind: api.AccountKind.IMPORTED, broker: 'zerodha', baseCurrency: 'INR'),
    ),
  );

  /// Uploads a tradebook to be read. Nothing is added to the account until [confirmImport].
  Future<api.ImportJob> createImport({
    required String accountId,
    required api.ImportSource source,
    required String fileName,
    required Uint8List bytes,
    required String key,
  }) => _signedIn(
    // The file part is built inside the call: a multipart body can be sent only once.
    () =>
        _ingress.createImport(key, accountId, source, http.MultipartFile.fromBytes('file', bytes, filename: fileName)),
    limit: uploadTimeout,
  );

  Future<api.ImportJob> confirmImport({required String importId, required String key}) =>
      _signedIn(() => _ingress.confirmImport(importId, key), limit: uploadTimeout);

  static final _random = Random.secure();

  /// A new idempotency key. Not an entity ID: those are only ever created by the server.
  static String newIdempotencyKey() =>
      'mobile-${List.generate(16, (_) => _random.nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';

  Future<api.InstrumentPage> instruments({String? query, String? cursor}) => _signedIn(
    () => _data.listInstruments(q: query == null || query.isEmpty ? null : query, cursor: cursor, limit: 50),
  );

  Future<api.Instrument> instrument(String instrumentId) => _signedIn(() => _data.getInstrument(instrumentId));

  /// Latest quotes. The server marks a stale quote; it never hides one.
  Future<api.QuoteList> quotes(List<String> instrumentIds) => _signedIn(() => _data.getQuotes(instrumentIds));

  Future<api.Portfolio> portfolio(String accountId) => _signedIn(() => _ledger.getPortfolio(accountId));

  Future<api.PositionPage> positions(String accountId, {String? cursor}) =>
      _signedIn(() => _ledger.listPositions(accountId, cursor: cursor, limit: 100));

  /// A signed-in call. When the access token has expired it is renewed once and the call
  /// is repeated. Only reads and idempotent requests go through here, so a repeat is safe.
  Future<T> _signedIn<T>(Future<T?> Function() request, {Duration? limit}) async {
    try {
      return await _call(request, limit: limit);
    } on ApiFailure catch (failure) {
      if (!failure.isUnauthenticated || !await renewAccess()) rethrow;
      return _call(request, limit: limit);
    }
  }

  /// The only way to renew the access token. Refresh tokens are single use, and the server
  /// revokes the session when one is used twice, so everyone who needs a renewal shares one.
  Future<bool> renewAccess() {
    final renew = onAccessExpired;
    if (renew == null) return Future.value(false);
    return _renewal ??= renew().whenComplete(() => _renewal = null);
  }

  Future<T> _call<T>(Future<T?> Function() request, {Duration? limit}) async {
    try {
      final result = await request().timeout(limit ?? timeout);
      if (result == null) {
        throw const ApiFailure(kind: ApiFailureKind.unexpected, detail: 'The server sent an empty answer.');
      }
      return result;
    } on api.ApiException catch (error) {
      throw failureFrom(error);
    } on SocketException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on TimeoutException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on http.ClientException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on FormatException catch (error) {
      throw ApiFailure(kind: ApiFailureKind.unexpected, detail: error.message);
      // The generated parser throws a TypeError, not an Exception, when a required field is
      // missing or an enum has a value this build does not know. Say so; never crash a screen.
      // ignore: avoid_catching_errors
    } on TypeError {
      throw const ApiFailure(kind: ApiFailureKind.unexpected, detail: _unreadable);
    }
  }

  static const _unreadable = 'The server sent an answer this version of the app could not read.';

  /// Reads the `application/problem+json` body the contract promises for every error.
  static ApiFailure failureFrom(api.ApiException error) {
    // The generated client reports a failed connection as status 400 with the cause inside.
    // An answer it could not read comes back as status 500 with the cause inside.
    if (error.innerException != null) {
      return error.code == HttpStatus.badRequest
          ? const ApiFailure(kind: ApiFailureKind.offline)
          : const ApiFailure(kind: ApiFailureKind.unexpected, detail: _unreadable);
    }
    Map<String, dynamic>? problem;
    try {
      final body = jsonDecode(error.message ?? '');
      if (body is Map<String, dynamic>) problem = body;
    } on FormatException {
      problem = null;
    }
    String? text(String key) => problem?[key] is String ? problem![key] as String : null;
    final status = error.code;
    final ApiFailureKind kind;
    if (status == 401) {
      kind = ApiFailureKind.unauthenticated;
    } else if (status >= 500) {
      kind = ApiFailureKind.server;
    } else {
      kind = ApiFailureKind.rejected;
    }
    return ApiFailure(
      kind: kind,
      status: status,
      code: text('code'),
      title: text('title'),
      detail: text('detail'),
      traceId: text('trace_id'),
    );
  }
}
