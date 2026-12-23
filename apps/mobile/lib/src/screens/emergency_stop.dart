import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';

/// The emergency stop, in the app bar of every signed-in screen. Never hidden behind a role,
/// a plan or a feature switch.
class EmergencyStopAction extends StatelessWidget {
  const EmergencyStopAction({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => IconButton(
    icon: Icon(Icons.dangerous_outlined, color: Theme.of(context).colorScheme.error),
    tooltip: Strings.emergencyStop,
    onPressed: () => Navigator.of(context)
        .push(MaterialPageRoute<void>(fullscreenDialog: true, builder: (_) => EmergencyStopScreen(session: session))),
  );
}

class EmergencyStopScreen extends StatefulWidget {
  const EmergencyStopScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<EmergencyStopScreen> createState() => _EmergencyStopScreenState();
}

class _EmergencyStopScreenState extends State<EmergencyStopScreen> {
  static const _workspace = '';

  late final _accounts = Loader(widget.session, () async {
    final all = await widget.session.backend.allAccounts();
    return [
      for (final a in all)
        if (a.kind == api.AccountKind.PAPER && a.status == api.AccountStatusEnum.ACTIVE) a,
    ];
  });
  late final _submission = Submission(widget.session);
  final _reason = TextEditingController();
  String? _chosen;
  bool _cancelOrders = true;
  api.Halt? _halt;

  @override
  void initState() {
    super.initState();
    _accounts.load();
  }

  @override
  void dispose() {
    _accounts.dispose();
    _submission.dispose();
    _reason.dispose();
    super.dispose();
  }

  Future<void> _stop(String target) async {
    final account = target == _workspace ? null : target;
    final reason = _reason.text.trim();
    final cancel = _cancelOrders;
    final halt = await _submission.send(
      (account, reason, cancel),
      (key) => widget.session.backend.createHalt(
        api.HaltCreate(
          scope: account == null ? api.HaltScope.TENANT : api.HaltScope.ACCOUNT,
          scopeId: account,
          reason: reason,
          cancelOpenOrders: cancel,
        ),
        key: key,
      ),
    );
    if (mounted && halt != null) setState(() => _halt = halt);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.emergencyStop),
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_accounts, _submission, _reason]),
        builder: (context, _) => ListView(
          padding: const EdgeInsets.all(16),
          children: _halt == null ? _form(context) : _result(context, _halt!),
        ),
      ),
    ),
  );

  List<Widget> _form(BuildContext context) {
    final accounts = _accounts.value?.$1 ?? const <api.Account>[];
    // An administrator or risk officer can stop the workspace even when the accounts cannot
    // be read. Anyone else is offered only the accounts they can stop.
    final wholeWorkspace = widget.session.me?.canSetLimits ?? true;
    final target = _chosen ?? (wholeWorkspace ? _workspace : accounts.firstOrNull?.accountId);
    final failure = _submission.failure;
    if (target == null) {
      return [
        if (_accounts.failure != null)
          FailureView(failure: _accounts.failure!, onRetry: _accounts.load)
        else if (_accounts.value == null)
          const Center(child: CircularProgressIndicator())
        else
          const Text(Strings.nothingToStop),
      ];
    }
    final busy = _submission.busy;
    return [
      const Text(Strings.stopIntro),
      const SizedBox(height: 16),
      DropdownButtonFormField<String>(
        initialValue: target,
        isExpanded: true,
        decoration: const InputDecoration(labelText: Strings.whatToStop, border: OutlineInputBorder()),
        items: [
          if (wholeWorkspace) const DropdownMenuItem(value: _workspace, child: Text(Strings.stopEverything)),
          for (final a in accounts)
            DropdownMenuItem(
              value: a.accountId,
              child: Text(Strings.onlyAccount(a.name), overflow: TextOverflow.ellipsis),
            ),
        ],
        onChanged: busy ? null : (value) => setState(() => _chosen = value),
      ),
      if (_accounts.failure != null) FailureView(failure: _accounts.failure!, onRetry: _accounts.load, compact: true),
      const SizedBox(height: 16),
      TextField(
        controller: _reason,
        enabled: !busy,
        maxLength: 500,
        minLines: 1,
        maxLines: 4,
        decoration: const InputDecoration(
          labelText: Strings.reason,
          helperText: Strings.recordedInAudit,
          border: OutlineInputBorder(),
        ),
      ),
      CheckboxListTile(
        contentPadding: EdgeInsets.zero,
        controlAffinity: ListTileControlAffinity.leading,
        title: const Text(Strings.cancelOpenOrders),
        subtitle: const Text(Strings.cancelOpenOrdersDetail),
        value: _cancelOrders,
        onChanged: busy ? null : (value) => setState(() => _cancelOrders = value ?? true),
      ),
      const SizedBox(height: 8),
      if (failure != null) ...[
        FailureView(failure: failure, compact: true),
        if (failure.isOutcomeUnknown) const WarningNote(Strings.stopNotConfirmed),
      ],
      FilledButton(
        style: dangerButton(context),
        onPressed: busy || _reason.text.trim().isEmpty ? null : () => _stop(target),
        child: const Text(Strings.stopNow),
      ),
      if (busy) const LinearProgressIndicator(minHeight: 2),
      TextButton(onPressed: busy ? null : () => Navigator.of(context).pop(), child: const Text(Strings.keepTrading)),
    ];
  }

  List<Widget> _result(BuildContext context, api.Halt halt) => [
    Semantics(liveRegion: true, child: Text(Strings.stopped, style: Theme.of(context).textTheme.titleMedium)),
    const SizedBox(height: 12),
    ValueRow(Strings.openOrdersWhenStopped, '${halt.openOrdersAtHalt}'),
    ValueRow(Strings.cancelRequestsSent, '${halt.cancelRequestsSent}'),
    if (halt.unresolvedExposure) const WarningNote(Strings.exposureOpen),
    const SizedBox(height: 12),
    const Text(Strings.stayStopped),
    const SizedBox(height: 16),
    FilledButton(onPressed: () => Navigator.of(context).pop(), child: const Text(Strings.done)),
  ];
}

class ResumeScreen extends StatefulWidget {
  const ResumeScreen({super.key, required this.session, required this.halt});

  final SessionController session;
  final api.Halt halt;

  @override
  State<ResumeScreen> createState() => _ResumeScreenState();
}

class _ResumeScreenState extends State<ResumeScreen> {
  late final _submission = Submission(widget.session);
  final _note = TextEditingController();
  bool _reconciled = false;

  @override
  void dispose() {
    _submission.dispose();
    _note.dispose();
    super.dispose();
  }

  Future<void> _resume() async {
    final note = _note.text.trim();
    final halt = await _submission.send(
      note,
      (key) => widget.session.backend.resumeHalt(
        widget.halt.haltId,
        api.HaltResume(approvalNote: note, reconciliationConfirmed: _reconciled),
        key: key,
      ),
    );
    if (mounted && halt != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.resumeTrading),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _note]),
        builder: (context, _) {
          final busy = _submission.busy;
          return ListView(
            padding: const EdgeInsets.all(16),
            children: [
              ValueRow(Strings.haltScope(widget.halt.scope), widget.halt.reason),
              const SizedBox(height: 8),
              const Text(Strings.resumeIntro),
              if (widget.halt.unresolvedExposure) const WarningNote(Strings.resumeExposure),
              const SizedBox(height: 16),
              TextField(
                controller: _note,
                enabled: !busy,
                maxLength: 500,
                minLines: 1,
                maxLines: 4,
                decoration: const InputDecoration(
                  labelText: Strings.approvalNote,
                  helperText: Strings.approvalNoteHint,
                  helperMaxLines: 2,
                  border: OutlineInputBorder(),
                ),
              ),
              CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                controlAffinity: ListTileControlAffinity.leading,
                title: const Text(Strings.reconciledCheck),
                value: _reconciled,
                onChanged: busy ? null : (value) => setState(() => _reconciled = value ?? false),
              ),
              if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
              const SizedBox(height: 8),
              FilledButton(
                onPressed: busy || !_reconciled || _note.text.trim().isEmpty ? null : _resume,
                child: const Text(Strings.resumeTrading),
              ),
              if (busy) const LinearProgressIndicator(minHeight: 2),
              TextButton(
                onPressed: busy ? null : () => Navigator.of(context).pop(),
                child: const Text(Strings.keepStopped),
              ),
            ],
          );
        },
      ),
    ),
  );
}
