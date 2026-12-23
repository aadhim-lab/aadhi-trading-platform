// V3-04.10, client side: open screens follow the server's hints, and lose nothing but speed
// when there is no live connection.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:aadhi_mobile/src/api/live_feed.dart';
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fakes.dart';

class FakeLine implements LiveConnection {
  final _out = StreamController<Object?>();
  @override
  int? closeCode;
  bool closed = false;

  @override
  Stream<Object?> get messages => _out.stream;
  @override
  Future<void> close() async => closed = true;

  void say(String kind, {String? topic, String? account}) => _out.add(
    jsonEncode({'kind': kind, 'topic': topic, 'account_id': account, 'at': '2026-12-23T10:00:00Z', 'simulated': true}),
  );
  void raw(Object? text) => _out.add(text);
  void end([int? code]) {
    closeCode = code;
    unawaited(_out.close());
  }
}

void main() {
  late List<FakeLine> lines;
  late List<Uri> addresses;
  late bool refuseLine;

  setUp(() {
    lines = [];
    addresses = [];
    refuseLine = false;
  });

  Future<LiveConnection> connect(Uri address) async {
    addresses.add(address);
    if (refuseLine) throw const SocketException('no route');
    lines.add(FakeLine());
    return lines.last;
  }

  Future<FakeServer> start(WidgetTester tester) async {
    tester.view.physicalSize = const Size(900, 4000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true, live: connect);
    addTearDown(t.session.live.dispose);
    var tickets = 0;
    t.server.answers['POST /v1/stream/tickets'] = (_) => {
      'ticket': 'st1.${++tickets}',
      'expires_at': '2026-12-23T10:00:30Z',
    };
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    // Not in runAsync: the timers of the live connection must follow the test's clock.
    unawaited(t.session.restore());
    await settle(tester);
    return t.server;
  }

  int alertReads(FakeServer server) => server.calls('/v1/alerts').length;

  testWidgets('V3-04.10: a change named by the server is read again at once', (tester) async {
    final server = await start(tester);
    expect(addresses.single.toString(), startsWith('wss://'));
    expect(addresses.single.path, '/v1/stream');
    expect(addresses.single.queryParameters, {'ticket': 'st1.1'});
    lines.single.say('READY');
    await settle(tester);
    final before = alertReads(server);
    lines.single.say('CHANGED', topic: 'orders', account: 'acc_other');
    await settle(tester);
    expect(alertReads(server), before);
    lines.single.say('CHANGED', topic: 'alerts');
    await settle(tester);
    expect(alertReads(server), before + 1);
    // READY can come again: hints before it may have been missed.
    lines.single.say('READY');
    await settle(tester);
    expect(alertReads(server), before + 2);
  });

  testWidgets('messages this version does not know change nothing and end nothing', (tester) async {
    final server = await start(tester);
    lines.single.say('READY');
    await settle(tester);
    final before = alertReads(server);
    lines.single
      ..raw('not json')
      ..raw([1, 2])
      ..raw('[]')
      ..say('SOMETHING')
      ..say('CHANGED', topic: 'weather')
      ..say('CHANGED');
    await settle(tester);
    expect(alertReads(server), before);
    expect(lines.single.closed, isFalse);
    lines.single.say('CHANGED', topic: 'alerts');
    await settle(tester);
    expect(alertReads(server), before + 1);
  });

  testWidgets('only the account concerned is read again', (tester) async {
    final server = await start(tester);
    lines.single.say('READY');
    await openSection(tester, Strings.trade);
    final account = server.calls('/v1/orders').last.url.queryParameters['account_id'];
    final before = server.calls('/v1/orders').length;
    lines.single.say('CHANGED', topic: 'orders', account: 'acc_other');
    await settle(tester);
    expect(server.calls('/v1/orders').length, before);
    lines.single.say('CHANGED', topic: 'orders', account: account);
    await settle(tester);
    expect(server.calls('/v1/orders').length, before + 1);
  });

  testWidgets('an ended connection is opened again with a new ticket, after a pause', (tester) async {
    await start(tester);
    lines.single.say('READY');
    await settle(tester);
    lines.single.end(4401);
    await tester.pump(const Duration(milliseconds: 500));
    expect(lines, hasLength(1));
    await tester.pump(const Duration(seconds: 2));
    await settle(tester);
    expect(lines, hasLength(2));
    expect(addresses.last.queryParameters, {'ticket': 'st1.2'});
  });

  testWidgets('with too many connections open it waits at least a minute', (tester) async {
    await start(tester);
    lines.single.end(4429);
    await tester.pump();
    await tester.pump(const Duration(seconds: 59));
    expect(lines, hasLength(1));
    await tester.pump(const Duration(seconds: 2));
    await settle(tester);
    expect(lines, hasLength(2));
  });

  testWidgets('a line that has gone silent is given up', (tester) async {
    await start(tester);
    lines.single.say('READY');
    await tester.pump(const Duration(seconds: 40));
    lines.single.say('HEARTBEAT');
    await tester.pump(const Duration(seconds: 40));
    expect(lines.single.closed, isFalse);
    await tester.pump(const Duration(seconds: 15));
    expect(lines.first.closed, isTrue);
    await tester.pump(const Duration(seconds: 3));
    await settle(tester);
    expect(lines, hasLength(2));
  });

  testWidgets('the pauses grow while it cannot connect, and the screens keep asking', (tester) async {
    refuseLine = true;
    final server = await start(tester);
    final before = alertReads(server);
    for (var second = 0; second < 300; second++) {
      await tester.pump(const Duration(seconds: 1));
    }
    expect(addresses.length, inInclusiveRange(4, 13));
    expect(alertReads(server), greaterThanOrEqualTo(before + 9));
  });

  testWidgets('it closes in the background and when signing out, and stays closed', (tester) async {
    final server = await start(tester);
    lines.single.say('READY');
    await settle(tester);
    for (final state in [AppLifecycleState.inactive, AppLifecycleState.hidden, AppLifecycleState.paused]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await tester.pump(const Duration(minutes: 5));
    expect(lines.single.closed, isTrue);
    for (final state in [AppLifecycleState.hidden, AppLifecycleState.inactive, AppLifecycleState.resumed]) {
      tester.binding.handleAppLifecycleStateChanged(state);
    }
    await settle(tester);
    expect(lines, hasLength(2));
    await openSection(tester, Strings.settings);
    await tester.tap(find.text(Strings.signOut));
    await settle(tester);
    expect(lines.last.closed, isTrue);
    await tester.pump(const Duration(minutes: 5));
    expect(lines, hasLength(2));
    expect(server.calls('/v1/stream/tickets'), hasLength(2));
  });

  testWidgets('a session refused at the ticket ends the sign-in', (tester) async {
    final server = await start(tester);
    server
      ..validAccess = 'gone'
      ..validRefresh = 'gone';
    lines.single.end(4401);
    await tester.pump();
    await tester.pump(const Duration(seconds: 3));
    await settle(tester);
    expect(find.text(Strings.sessionEnded), findsOneWidget);
    await tester.pump(const Duration(minutes: 5));
    expect(lines, hasLength(1));
  });
}
