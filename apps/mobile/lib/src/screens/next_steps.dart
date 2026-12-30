import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'emergency_stop.dart';

/// Takes the person to where a step is done, and ends once they are back.
typedef OnStep = Future<void> Function(api.NextStep step, String? accountId);

/// What holds the person up and the one thing to do about it, as the server found it. The app
/// concludes nothing itself, and nothing here resumes or places anything.
class NextStepsCard extends StatefulWidget {
  const NextStepsCard({
    super.key,
    required this.session,
    required this.active,
    required this.onStep,
    this.always = false,
  });

  final SessionController session;

  /// Whether the card is in sight. Out of sight it is not read.
  final bool active;
  final OnStep onStep;

  /// Says so when there is nothing to do, in place of showing nothing.
  final bool always;

  @override
  State<NextStepsCard> createState() => _NextStepsCardState();
}

class _NextStepsCardState extends State<NextStepsCard> {
  late final _steps = Loader(widget.session, () => widget.session.backend.nextSteps());
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _timer = ForegroundTimer(const Duration(minutes: 1), _again);
    _stopListening = widget.session.live.listen({api.StreamTopic.risk, api.StreamTopic.bots}, _onEvent);
    _again();
  }

  @override
  void didUpdateWidget(NextStepsCard old) {
    super.didUpdateWidget(old);
    if (widget.active && !old.active) _again();
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _steps.dispose();
    super.dispose();
  }

  /// One answer takes nine reads on the server, so a run of events asks once. The timer catches
  /// what came in between.
  void _onEvent() {
    final read = _steps.readAt;
    if (read == null || DateTime.now().difference(read) >= const Duration(seconds: 15)) _again();
  }

  void _again() {
    if (widget.active) _steps.load();
  }

  Future<void> _take(api.NextStep step, String? accountId) async {
    await widget.onStep(step, accountId);
    if (mounted) await _steps.load();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _steps,
    builder: (context, _) {
      final list = _steps.value?.$1;
      final failure = _steps.failure;
      final nothing = failure == null && (list == null || (list.items.isEmpty && list.complete));
      if (nothing && !widget.always) return const SizedBox.shrink();
      return Card(
        margin: const EdgeInsets.only(bottom: 16),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  Expanded(child: Text(Strings.nextSteps, style: Theme.of(context).textTheme.titleMedium)),
                  const SimulatedBadge(),
                ],
              ),
              // Steps from before a failure may be settled by now, so they are not shown as current.
              if (failure != null)
                FailureView(failure: failure, onRetry: _steps.load, compact: true)
              else if (list == null)
                const LinearProgressIndicator(minHeight: 2)
              else ...[
                if (list.items.isEmpty && list.complete) const Text(Strings.nextStepsNone),
                for (final (at, step) in list.items.indexed) ...[
                  if (at > 0) const Divider(height: 24),
                  _Step(step, onTake: () => _take(step, list.accountId)),
                ],
                if (!list.complete) const WarningNote(Strings.nextStepsNotComplete),
              ],
            ],
          ),
        ),
      );
    },
  );
}

class _Step extends StatelessWidget {
  const _Step(this.step, {required this.onTake});

  final api.NextStep step;
  final VoidCallback onTake;

  /// Steps that open one bot, order or guided start are of no use without its ID.
  static const _needSubject = {'OPEN_GUIDED_START', 'OPEN_BOT', 'OPEN_ORDER'};

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final label = _needSubject.contains(step.action) && step.subjectId == null ? null : Strings.stepAction(step.action);
    final waits = step.kind == api.NextStepKindEnum.WAIT;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SizedBox(height: 8),
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(
              switch (step.kind) {
                api.NextStepKindEnum.ACT => Icons.warning_amber,
                api.NextStepKindEnum.WAIT => Icons.schedule,
                api.NextStepKindEnum.OFFER => Icons.explore_outlined,
              },
              size: 20,
              color: step.kind == api.NextStepKindEnum.ACT ? colors.warning : null,
              semanticLabel: Strings.stepKind(step.kind),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(step.title, style: const TextStyle(fontWeight: FontWeight.w600)),
                  Text(step.text),
                ],
              ),
            ),
          ],
        ),
        if (label != null) ...[
          const SizedBox(height: 8),
          if (waits)
            OutlinedButton(onPressed: onTake, child: Text(label))
          else
            FilledButton(onPressed: onTake, child: Text(label)),
        ],
      ],
    );
  }
}

/// The answer to "how do I go on?", opened from the button at the top of every section.
class NextStepsScreen extends StatelessWidget {
  const NextStepsScreen({
    super.key,
    required this.session,
    required this.onStep,
    required this.onAssistant,
    required this.onGuide,
  });

  final SessionController session;
  final OnStep onStep;
  final VoidCallback onAssistant;
  final VoidCallback onGuide;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.nextSteps),
      actions: [EmergencyStopAction(session: session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          NextStepsCard(session: session, active: true, always: true, onStep: onStep),
          OutlinedButton(onPressed: onAssistant, child: const Text(Strings.askAssistant)),
          const SizedBox(height: 8),
          OutlinedButton(onPressed: onGuide, child: const Text(Strings.readGuide)),
        ],
      ),
    ),
  );
}
