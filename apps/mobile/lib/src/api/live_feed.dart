import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../session/session_controller.dart';
import 'backend.dart';

/// Opens a live connection. The texts end when it closes; [closeCode] is then known.
abstract interface class LiveConnection {
  Stream<Object?> get messages;
  int? get closeCode;
  Future<void> close();
}

typedef LiveConnector = Future<LiveConnection> Function(Uri address);

Future<LiveConnection> openWebSocket(Uri address) async => _Socket(await WebSocket.connect(address.toString()));

class _Socket implements LiveConnection {
  _Socket(this._socket);

  final WebSocket _socket;

  @override
  Stream<Object?> get messages => _socket;
  @override
  int? get closeCode => _socket.closeCode;
  @override
  Future<void> close() => _socket.close();
}

/// The server's hints that something changed, so an open screen reads it again at once.
///
/// A hint carries no data: every number still comes from the ordinary, permission-checked
/// calls. A missing connection costs only speed, because the screens go on asking on their own.
class LiveFeed {
  LiveFeed(this._session, this._connect, {Random? random}) : _random = random ?? Random() {
    if (_connect != null) _session.addListener(_follow);
  }

  /// A heartbeat comes about every 20 seconds. After this long without one the line is dead.
  static const silence = Duration(seconds: 50);
  static const openTimeout = Duration(seconds: 15);
  static const _longestPause = Duration(minutes: 2);
  static const _tooManyConnections = 4429;

  final SessionController _session;
  final LiveConnector? _connect;
  final Random _random;
  final _listeners = <_Listener>[];

  /// Raised whenever a connection is given up, so that nothing of it is heeded afterwards.
  int _attempt = 0;
  int _failures = 0;
  bool _foreground = true;
  bool _wanted = false;
  bool _connected = false;
  LiveConnection? _connection;
  StreamSubscription<Object?>? _messages;
  Timer? _retry;
  Timer? _watchdog;

  /// True between the server's READY and the end of the connection.
  bool get connected => _connected;

  /// Calls [changed] when one of [topics] changed, for [accountId] when one is given, and when
  /// earlier hints may have been missed. Returns what stops it.
  VoidCallback listen(Set<api.StreamTopic> topics, VoidCallback changed, {String? accountId}) {
    final listener = _Listener(topics, accountId, changed);
    _listeners.add(listener);
    return () => _listeners.remove(listener);
  }

  void leftForeground() {
    _foreground = false;
    _follow();
  }

  void returnedToForeground() {
    _foreground = true;
    _follow();
  }

  void dispose() {
    _session.removeListener(_follow);
    _wanted = false;
    _listeners.clear();
    _drop();
  }

  /// Connected while someone is signed in and looking.
  void _follow() {
    final wanted = _connect != null && _foreground && _session.status == SessionStatus.signedIn;
    if (wanted == _wanted) return;
    _wanted = wanted;
    _failures = 0;
    _drop();
    if (wanted) unawaited(_open());
  }

  Future<void> _open() async {
    final attempt = ++_attempt;
    LiveConnection? opened;
    try {
      final ticket = await _session.backend.streamTicket();
      if (attempt != _attempt) return;
      final connecting = _connect!(_address(ticket.ticket));
      try {
        opened = await connecting.timeout(openTimeout);
      } on TimeoutException {
        // It may still open later. Nobody is waiting for it then.
        unawaited(connecting.then((late) => late.close()).catchError((Object _) {}));
        rethrow;
      }
    } on ApiFailure catch (failure) {
      if (attempt != _attempt) return;
      _session.reportFailure(failure);
    } on IOException {
      // Tried again below.
    } on TimeoutException {
      // Tried again below.
    }
    if (attempt != _attempt) {
      unawaited(opened?.close());
      return;
    }
    if (opened == null) return _tryLater();
    final connection = _connection = opened;
    _listenForLife();
    _messages = connection.messages.listen(
      _heard,
      onError: (Object _) => _ended(connection),
      onDone: () => _ended(connection),
      cancelOnError: true,
    );
  }

  Uri _address(String ticket) {
    final base = Uri.parse(_session.backend.baseUrl);
    return base.replace(
      scheme: base.scheme == 'http' ? 'ws' : 'wss',
      path: '${base.path}/v1/stream',
      queryParameters: {'ticket': ticket},
    );
  }

  void _heard(Object? text) {
    _listenForLife();
    final (kind, topic, account) = _read(text);
    switch (kind) {
      case api.StreamMessageKind.READY:
        _connected = true;
        _tell((_) => true);
      case api.StreamMessageKind.HEARTBEAT:
        // Only a line that lasts counts as good. One that closes at once keeps the pauses growing.
        _failures = 0;
      case api.StreamMessageKind.CHANGED:
        if (topic != null) {
          _tell((l) => l.topics.contains(topic) && (l.account == null || account == null || l.account == account));
        }
      case _:
        break;
    }
  }

  /// A message this version does not know is left alone; the screens' own reads still come.
  static (api.StreamMessageKind?, api.StreamTopic?, String?) _read(Object? text) {
    if (text is! String) return (null, null, null);
    try {
      return switch (jsonDecode(text)) {
        {'kind': final String kind} && final Map<String, dynamic> message => (
          api.StreamMessageKind.fromJson(kind),
          api.StreamTopic.fromJson(message['topic']),
          message['account_id'] is String ? message['account_id'] as String : null,
        ),
        _ => (null, null, null),
      };
    } on FormatException {
      return (null, null, null);
    }
  }

  void _tell(bool Function(_Listener) concerned) {
    for (final listener in _listeners.where(concerned).toList()) {
      // One told before it may have closed another.
      if (_listeners.contains(listener)) listener.changed();
    }
  }

  void _listenForLife() {
    _watchdog?.cancel();
    _watchdog = Timer(silence, () {
      _drop();
      _tryLater();
    });
  }

  void _ended(LiveConnection connection) {
    if (!identical(connection, _connection)) return;
    final tooMany = connection.closeCode == _tooManyConnections;
    _drop();
    _tryLater(atLeast: tooMany ? const Duration(minutes: 1) : Duration.zero);
  }

  /// A growing pause with a random part, so that a restarted server is not met by everyone at once.
  void _tryLater({Duration atLeast = Duration.zero}) {
    if (!_wanted) return;
    final longest = min(_longestPause.inMilliseconds, 2000 << min(_failures++, 10));
    final pause = Duration(milliseconds: longest ~/ 2 + _random.nextInt(longest ~/ 2 + 1));
    _retry?.cancel();
    _retry = Timer(pause > atLeast ? pause : atLeast, () => unawaited(_open()));
  }

  void _drop() {
    _attempt++;
    _connected = false;
    _retry?.cancel();
    _watchdog?.cancel();
    unawaited(_messages?.cancel());
    _messages = null;
    unawaited(_connection?.close());
    _connection = null;
  }
}

class _Listener {
  const _Listener(this.topics, this.account, this.changed);

  final Set<api.StreamTopic> topics;
  final String? account;
  final VoidCallback changed;
}
