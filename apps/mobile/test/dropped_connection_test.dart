import 'dart:convert';
import 'dart:io';

import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:flutter_test/flutter_test.dart';

/// A server on real sockets that closes a connection the moment it is used a second time, as
/// a server does that gives up an idle connection just when the app takes it up again.
class _ClosingServer {
  _ClosingServer(this._socket) {
    _socket.listen((connection) {
      var used = 0;
      connection.listen((bytes) {
        final line = ascii.decode(bytes, allowInvalid: true).split('\r\n').first;
        asked.add(line.split(' ').take(2).join(' '));
        if (++used > 1 || refuseAll) return connection.destroy();
        const body = '{"items":[],"next_cursor":null}';
        connection.write(
          'HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: ${body.length}\r\n\r\n$body',
        );
      }, onError: (_) {});
    });
  }

  static Future<_ClosingServer> start() async => _ClosingServer(await ServerSocket.bind('127.0.0.1', 0));

  final ServerSocket _socket;
  final List<String> asked = [];
  bool refuseAll = false;

  String get address => 'http://127.0.0.1:${_socket.port}';
  Future<void> stop() => _socket.close();
}

void main() {
  late _ClosingServer server;
  late Backend backend;

  setUp(() async {
    server = await _ClosingServer.start();
    addTearDown(server.stop);
    backend = Backend(baseUrl: server.address);
  });

  test('a read is asked again when the server closed the idle connection', () async {
    expect(await backend.allHalts(), isEmpty);
    expect(await backend.allHalts(), isEmpty);
    expect(server.asked, hasLength(3));
  });

  test('when every try is dropped, the read says that the server cannot be reached', () async {
    server.refuseAll = true;
    await expectLater(
      backend.allHalts(),
      throwsA(isA<ApiFailure>().having((failure) => failure.kind, 'kind', ApiFailureKind.offline)),
    );
    expect(server.asked, hasLength(3));
  });

  test('a request that changes something is never repeated by itself', () async {
    server.refuseAll = true;
    await expectLater(
      backend.signIn(email: 'a@example.com', password: 'secret', deviceName: 'phone'),
      throwsA(isA<ApiFailure>()),
    );
    expect(server.asked, hasLength(1));
  });
}
