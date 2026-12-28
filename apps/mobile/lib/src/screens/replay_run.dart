import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/widgets.dart';

import '../api/backend.dart';
import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../session/session_controller.dart';

/// Asks for a replay and follows it until it has finished.
mixin ReplayRun<W extends StatefulWidget> on State<W> {
  SessionController get session;

  late final submission = Submission(session);
  api.ScenarioJob? job;
  Loader<api.ScenarioJob>? _progress;
  ForegroundTimer? _timer;

  static bool isRunning(api.ScenarioJob job) =>
      job.status == api.ScenarioJobStatusEnum.QUEUED || job.status == api.ScenarioJobStatusEnum.RUNNING;

  bool get busy {
    final latest = job;
    return submission.busy || (latest != null && isRunning(latest));
  }

  ApiFailure? get runFailure => submission.failure ?? _progress?.failure;

  @override
  void dispose() {
    _stopFollowing();
    submission.dispose();
    super.dispose();
  }

  void _stopFollowing() {
    _timer?.dispose();
    _timer = null;
    _progress?.dispose();
    _progress = null;
  }

  Future<void> run(Object intent, Future<api.ScenarioJob> Function(String key) request) async {
    final started = await submission.send(intent, request);
    if (!mounted || started == null) return;
    setState(() => job = started);
    if (isRunning(started)) _follow(started.replayId);
  }

  void _follow(String replayId) {
    _stopFollowing();
    final progress = _progress = Loader(session, () => session.backend.replay(replayId));
    progress.addListener(() {
      if (progress.loading) return;
      setState(() => job = progress.value?.$1 ?? job);
      if (!isRunning(job!)) {
        _timer?.dispose();
        _timer = null;
      }
    });
    _timer = ForegroundTimer(const Duration(seconds: 2), () {
      if (!progress.loading) progress.load();
    });
  }
}
