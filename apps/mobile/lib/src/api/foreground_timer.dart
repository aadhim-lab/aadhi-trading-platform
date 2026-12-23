import 'dart:async';

import 'package:flutter/widgets.dart';

import 'live_feed.dart';

/// Repeats [tick] while the app is on screen. In the background it stays quiet, and it ticks
/// at once when the app comes back, so the screen never shows an old state as current.
///
/// With a [live] connection the server says when something changed, so it ticks only every
/// [_whileLive], in case a hint was lost.
class ForegroundTimer {
  ForegroundTimer(Duration every, this.tick, {LiveFeed? live}) {
    var waited = Duration.zero;
    _timer = Timer.periodic(every, (_) {
      if (!_foreground) return;
      waited += every;
      if ((live?.connected ?? false) && waited < _whileLive) return;
      waited = Duration.zero;
      tick();
    });
    _lifecycle = AppLifecycleListener(
      onHide: () => _foreground = false,
      onResume: () {
        _foreground = true;
        tick();
      },
    );
  }

  static const _whileLive = Duration(seconds: 30);

  final VoidCallback tick;
  late final Timer _timer;
  late final AppLifecycleListener _lifecycle;
  bool _foreground = true;

  void dispose() {
    _timer.cancel();
    _lifecycle.dispose();
  }
}
