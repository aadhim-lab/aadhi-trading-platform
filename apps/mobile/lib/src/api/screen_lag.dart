import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/widgets.dart';

/// How old a real price is when it stands on the screen (V3-17.08, docs/adr/0050).
///
/// It adds up what the server says about its own side (`served_at - as_of`) and the time from
/// sending the request until the prices were drawn, on a stopwatch here. Two clocks are never
/// compared. The number goes out once, with the next request for prices, and says nothing about
/// the person. Generated and stale prices do not count, and neither does an answer that came
/// while the app was not on the screen.
class ScreenLag {
  ScreenLag({Stopwatch Function()? stopwatch}) : _stopwatch = stopwatch ?? Stopwatch.new {
    _lifecycle = AppLifecycleListener(onHide: _forget);
  }

  /// The most the contract takes. A longer wait is sent as this, never left out: leaving out
  /// the worst would make the total look better than it was.
  static const longest = 600000;

  final Stopwatch Function() _stopwatch;
  late final AppLifecycleListener _lifecycle;
  int _round = 0;
  int? _measured;

  void _forget() {
    _round++;
    _measured = null;
  }

  /// Runs the requests for the prices of one screen, one after another. The first carries the
  /// number of the prices before them. All of them are drawn together, so the oldest price
  /// among all of them counts, each with the time since its own request.
  Future<List<api.QuoteList>> around(Iterable<Future<api.QuoteList> Function(int? screenLagMs)> requests) async {
    var before = _measured;
    _forget(); // told once, and an answer still being drawn is replaced by this one
    final round = _round;
    final answers = <api.QuoteList>[];
    final waits = <(Duration, Stopwatch)>[];
    for (final request in requests) {
      final watch = _stopwatch()..start();
      try {
        answers.add(await request(before));
      } on Object {
        // Not told after all. A slow answer is often followed by none, and must not get lost.
        if (round == _round) _measured = before;
        rethrow;
      }
      before = null;
      if (_atTheServer(answers.last) case final age?) waits.add((age, watch));
    }
    if (waits.isNotEmpty && _onScreen && round == _round) _whenDrawn(round, waits);
    return answers;
  }

  Future<void> _whenDrawn(int round, List<(Duration, Stopwatch)> waits) async {
    await WidgetsBinding.instance.endOfFrame;
    if (round != _round) return;
    final longestWait = [for (final (age, watch) in waits) (age + watch.elapsed).inMicroseconds].reduce(max);
    _measured = min((longestWait / Duration.microsecondsPerMillisecond).ceil(), longest);
  }

  static bool get _onScreen => switch (WidgetsBinding.instance.lifecycleState) {
    AppLifecycleState.hidden || AppLifecycleState.paused || AppLifecycleState.detached => false,
    _ => true,
  };

  /// The age of the oldest price that counts, when the answer left the server.
  static Duration? _atTheServer(api.QuoteList answer) {
    final served = answer.servedAt;
    if (served == null) return null;
    Duration? oldest;
    for (final quote in answer.items) {
      if (quote.stale || quote.dataSource == api.DataSource.SYNTHETIC) continue;
      final age = served.difference(quote.asOf);
      if (oldest == null || age > oldest) oldest = age;
    }
    return oldest == null || oldest.isNegative ? null : oldest;
  }

  void dispose() => _lifecycle.dispose();
}
