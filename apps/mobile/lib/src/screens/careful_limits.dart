import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../risk/limit_fields.dart';
import '../risk/start_limits.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'emergency_stop.dart';

/// The limits by name, only those that are set.
class LimitValues extends StatelessWidget {
  const LimitValues(this.limits, {super.key});

  final api.RiskLimits limits;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      for (final field in LimitField.values)
        if (field.among(limits) case final value?) ValueRow(field.label, value),
    ],
  );
}

/// What the confirmation of a guided start sets first, or why it cannot be given yet. Empty
/// when limits are in force.
class StartLimitsNote extends StatelessWidget {
  const StartLimitsNote(this.limits, {super.key, required this.onOpenRisk});

  final StartLimits limits;
  final VoidCallback onOpenRisk;

  @override
  Widget build(BuildContext context) {
    final suggestion = limits.suggestion;
    if (limits.policy != null) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (suggestion == null) ...[
          const WarningNote(Strings.guidedNoLimits),
          OutlinedButton(onPressed: onOpenRisk, child: const Text(Strings.guidedToRisk)),
        ] else ...[
          const SizedBox(height: 8),
          const Text(Strings.guidedFirstLimits, style: TextStyle(fontWeight: FontWeight.w600)),
          Text(suggestion.statement),
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: const Text(Strings.guidedLimitsYouApprove),
            children: [LimitValues(suggestion.limits)],
          ),
        ],
      ],
    );
  }
}

/// Limits worked out by the risk service for an account that has none, taken over with one
/// press. Nothing is set before it. Closes with true once they are set.
class CarefulLimitsScreen extends StatefulWidget {
  const CarefulLimitsScreen({super.key, required this.session, required this.accountId, this.onOpenRisk});

  final SessionController session;
  final String accountId;

  /// Null when the Risk screen is the one below.
  final VoidCallback? onOpenRisk;

  @override
  State<CarefulLimitsScreen> createState() => _CarefulLimitsScreenState();
}

class _CarefulLimitsScreenState extends State<CarefulLimitsScreen> {
  late final _suggestion = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.suggestedLimits(widget.accountId)),
  );
  late final _submission = Submission(widget.session);

  @override
  void initState() {
    super.initState();
    _suggestion.load();
  }

  @override
  void dispose() {
    _suggestion.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _use(api.RiskLimits limits) async {
    final saved = await _submission.send(
      limits,
      (key) => widget.session.backend.updateRiskPolicy(widget.accountId, limits, version: 0, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop(true);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.carefulLimits),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_suggestion, _submission]),
        builder: (context, _) {
          final suggestion = _suggestion.value?.$1;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_suggestion.failure != null)
                  FailureView(failure: _suggestion.failure!, onRetry: _suggestion.load, compact: true)
                else if (suggestion == null)
                  const LinearProgressIndicator(minHeight: 2),
                if (suggestion != null) ...[
                  Text(suggestion.statement),
                  const SizedBox(height: 16),
                  LimitValues(suggestion.limits),
                  if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                  const SizedBox(height: 16),
                  FilledButton(
                    onPressed: _submission.busy ? null : () => _use(suggestion.limits),
                    child: const Text(Strings.useTheseLimits),
                  ),
                  if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
                ],
                const SizedBox(height: 8),
                OutlinedButton(
                  onPressed: _submission.busy
                      ? null
                      : () {
                          Navigator.of(context).pop(false);
                          widget.onOpenRisk?.call();
                        },
                  child: const Text(Strings.chooseOwnLimits),
                ),
              ],
            ),
          );
        },
      ),
    ),
  );
}
