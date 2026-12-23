import 'dart:async';

import 'package:flutter/widgets.dart';

/// Repeats [tick] while the app is on screen. In the background it stays quiet, and it ticks
/// at once when the app comes back, so the screen never shows an old state as current.
class ForegroundTimer {
  ForegroundTimer(Duration every, this.tick) {
    _timer = Timer.periodic(every, (_) {
      if (_foreground) tick();
    });
    _lifecycle = AppLifecycleListener(
      onHide: () => _foreground = false,
      onResume: () {
        _foreground = true;
        tick();
      },
    );
  }

  final VoidCallback tick;
  late final Timer _timer;
  late final AppLifecycleListener _lifecycle;
  bool _foreground = true;

  void dispose() {
    _timer.cancel();
    _lifecycle.dispose();
  }
}
