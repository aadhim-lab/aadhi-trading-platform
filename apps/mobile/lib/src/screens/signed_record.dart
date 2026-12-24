import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../reports/file_sharer.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';

/// Makes a signed copy of a decision's record, hands on its files and has its signatures
/// checked. The server signs and checks; the phone passes the files on unchanged.
class SignedRecordCard extends StatefulWidget {
  const SignedRecordCard({super.key, required this.session, required this.decisionId});

  final SessionController session;
  final String decisionId;

  @override
  State<SignedRecordCard> createState() => _SignedRecordCardState();
}

class _SignedRecordCardState extends State<SignedRecordCard> {
  late final _submission = Submission(widget.session);
  api.PassportExport? _copy;
  Loader<api.PassportExport>? _progress;
  ForegroundTimer? _timer;

  /// Whether a file is being fetched or checked, and what came of the last one.
  bool _working = false;
  ApiFailure? _fileFailure;
  bool _notShared = false;
  api.PassportVerification? _checked;

  @override
  void dispose() {
    _stopFollowing();
    _submission.dispose();
    super.dispose();
  }

  void _stopFollowing() {
    _timer?.dispose();
    _timer = null;
    _progress?.dispose();
    _progress = null;
  }

  static bool _queued(api.PassportExport? copy) => copy?.status == api.PassportExportStatusEnum.QUEUED;

  Future<void> _make() async {
    final id = widget.decisionId;
    final copy = await _submission.send(id, (key) => widget.session.backend.exportDecision(id, key: key));
    if (!mounted || copy == null) return;
    setState(() {
      _copy = copy;
      _checked = null;
      _fileFailure = null;
      _notShared = false;
    });
    _stopFollowing();
    if (_queued(copy)) _follow(copy.exportId);
  }

  void _follow(String exportId) {
    final progress = _progress = Loader(widget.session, () => widget.session.backend.decisionExport(exportId));
    progress.addListener(() {
      if (progress.loading) return;
      setState(() => _copy = progress.value?.$1 ?? _copy);
      if (!_queued(_copy)) {
        _timer?.dispose();
        _timer = null;
      }
    });
    _timer = ForegroundTimer(const Duration(seconds: 2), () {
      if (!progress.loading) progress.load();
    });
  }

  /// One thing at a time with the files of the copy.
  Future<void> _work(Future<void> Function(Backend backend) task) async {
    setState(() {
      _working = true;
      _fileFailure = null;
      _notShared = false;
    });
    ApiFailure? failure;
    var notShared = false;
    try {
      await task(widget.session.backend);
    } on ApiFailure catch (error) {
      failure = error;
      widget.session.reportFailure(error);
      await _readAgain();
    } on Exception {
      notShared = true;
    }
    if (!mounted) return;
    setState(() {
      _working = false;
      _fileFailure = failure;
      _notShared = notShared;
    });
  }

  /// A copy expires. Its state then says so, and a new one can be made.
  Future<void> _readAgain() async {
    try {
      _copy = await widget.session.backend.decisionExport(_copy!.exportId);
    } on ApiFailure {
      // The first failure is the one shown.
    }
  }

  Future<void> _share(BuildContext button, String exportId, api.PassportExportFormat format) {
    final share = FileSharerScope.from(button);
    final (extension, type) = switch (format) {
      api.PassportExportFormat.JSON_MANIFEST => ('json', 'application/json'),
      api.PassportExportFormat.PDF => ('pdf', 'application/pdf'),
      _ => ('csv', 'text/csv'),
    };
    return _work((backend) async {
      final bytes = await backend.decisionExportFile(exportId, format);
      await share(name: '${widget.decisionId}.$extension', type: type, bytes: bytes);
    });
  }

  Future<void> _check(String exportId) {
    setState(() => _checked = null);
    return _work((backend) async {
      final file = await backend.decisionExportFile(exportId, api.PassportExportFormat.JSON_MANIFEST);
      _checked = await backend.verifyManifest(file);
    });
  }

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: ListenableBuilder(
        listenable: _submission,
        builder: (context, _) {
          final copy = _copy;
          final making = _submission.busy || _queued(copy);
          final ready = copy?.status == api.PassportExportStatusEnum.READY;
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(Strings.signedRecord, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 8),
              const Text(Strings.signedNote),
              if (copy?.status == api.PassportExportStatusEnum.FAILED) const WarningNote(Strings.copyFailed),
              if (copy?.status == api.PassportExportStatusEnum.EXPIRED) const WarningNote(Strings.copyExpired),
              if (_submission.failure ?? _progress?.failure ?? _fileFailure case final failure?)
                FailureView(failure: failure, compact: true),
              if (_notShared) const WarningNote(Strings.fileNotShared),
              const SizedBox(height: 8),
              // The person is about to hand this copy on.
              SharingNotice(copy?.sharingNotice),
              if (ready && copy != null)
                ..._files(copy)
              else
                OutlinedButton(onPressed: making ? null : _make, child: const Text(Strings.makeCopy)),
              if (making || _working) const LinearProgressIndicator(minHeight: 2),
            ],
          );
        },
      ),
    ),
  );

  List<Widget> _files(api.PassportExport copy) => [
    for (final format in api.PassportExportFormat.values)
      if (copy.downloadUrls.containsKey(format.toString()))
        Builder(
          builder: (button) => Align(
            alignment: AlignmentDirectional.centerStart,
            child: TextButton.icon(
              onPressed: _working ? null : () => _share(button, copy.exportId, format),
              icon: const Icon(Icons.ios_share),
              label: Text(Strings.recordFormat(format)),
            ),
          ),
        ),
    if (_checked case final checked?) Semantics(liveRegion: true, child: _verdict(checked)),
    const SizedBox(height: 8),
    FilledButton(onPressed: _working ? null : () => _check(copy.exportId), child: const Text(Strings.checkSignatures)),
  ];

  Widget _verdict(api.PassportVerification checked) {
    final said = '${Strings.verification(checked.status)} ${Strings.eventsChecked(checked.checkedEvents)}';
    return checked.valid
        ? Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Icon(Icons.verified_user_outlined),
              const SizedBox(width: 8),
              Expanded(child: Text(said)),
            ],
          )
        : WarningNote(said);
  }
}
