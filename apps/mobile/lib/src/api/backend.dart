import 'dart:async';
import 'dart:convert';
import 'dart:io';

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
  }

  final api.HttpBearerAuth _bearer;
  late final api.ApiClient _client;
  late final api.ControlApi _control;
  final Duration timeout;
  String? _accessToken;

  String get baseUrl => _client.basePath;

  /// Held in memory only. The session keeps the stored copy in the Keystore or Keychain.
  set accessToken(String? value) => _accessToken = value;

  Future<api.Me> me() => _call(() => _control.getMe());

  Future<api.AccountPage> accounts({String? cursor}) => _call(() => _control.listAccounts(cursor: cursor));

  Future<T> _call<T>(Future<T?> Function() request) async {
    try {
      final result = await request().timeout(timeout);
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
    }
  }

  /// Reads the `application/problem+json` body the contract promises for every error.
  static ApiFailure failureFrom(api.ApiException error) {
    // The generated client reports a failed connection as status 400 with the cause inside.
    // An answer it could not read comes back as status 500 with the cause inside.
    if (error.innerException != null) {
      return error.code == HttpStatus.badRequest
          ? const ApiFailure(kind: ApiFailureKind.offline)
          : const ApiFailure(
              kind: ApiFailureKind.unexpected,
              detail: 'The server sent an answer the app could not read.',
            );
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
