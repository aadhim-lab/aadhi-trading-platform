import 'package:http/http.dart' as http;

/// Asks again when the connection dropped during a read.
///
/// A server closes a connection that was idle for a while. When the app takes it up again at
/// that very moment, the request fails although the server is well. Several idle connections
/// can end together, so a read is tried three times in all, without waiting.
///
/// Only a GET is repeated here. Anything that changes something is repeated by the person, with
/// the same idempotency key (see `Submission`), because the server may have acted already.
class ReadAgainClient extends http.BaseClient {
  ReadAgainClient(this._inner);

  static const _tries = 3;
  final http.Client _inner;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    if (request is! http.Request || request.method != 'GET') return _inner.send(request);
    for (var attempt = 1; ; attempt++) {
      try {
        return await _inner.send(attempt == 1 ? request : _copy(request));
      } on http.ClientException {
        if (attempt == _tries) rethrow;
      }
    }
  }

  /// A request can be sent only once.
  static http.Request _copy(http.Request request) => http.Request(request.method, request.url)
    ..headers.addAll(request.headers)
    ..followRedirects = request.followRedirects
    ..maxRedirects = request.maxRedirects
    ..persistentConnection = request.persistentConnection
    ..bodyBytes = request.bodyBytes;

  @override
  void close() => _inner.close();
}
