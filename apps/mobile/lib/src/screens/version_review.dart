import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/strategy_code.dart';
import 'emergency_stop.dart';
import 'evidence_card.dart';

/// Every version with the decision on it, newest first: reviewing one, and going back to an
/// approved one.
class ApprovalCard extends StatefulWidget {
  const ApprovalCard({
    super.key,
    required this.session,
    required this.strategy,
    required this.onReview,
    required this.onChanged,
  });

  final SessionController session;
  final api.Strategy strategy;
  final ValueChanged<api.StrategyVersion> onReview;

  /// The version in force may have changed, so the strategy has to be read again.
  final Future<void> Function() onChanged;

  @override
  State<ApprovalCard> createState() => _ApprovalCardState();
}

class _ApprovalCardState extends State<ApprovalCard> {
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _submission.dispose();
    super.dispose();
  }

  Future<void> _use(api.StrategyVersion version) async {
    final backend = widget.session.backend;
    // A new request each time: going back and forth between two versions is not a repeat.
    await _submission.send(
      Object(),
      (key) => backend.rollBackStrategy(
        version.strategyId,
        versionId: version.strategyVersionId,
        specHash: version.specHash,
        key: key,
      ),
    );
    if (mounted) await widget.onChanged();
  }

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: ListenableBuilder(
        listenable: _submission,
        builder: (context, _) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(Strings.approval, style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 8),
            const Text(Strings.approvalIntro),
            if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
            if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
            for (final version in widget.strategy.versions.reversed) ..._version(context, version),
          ],
        ),
      ),
    ),
  );

  List<Widget> _version(BuildContext context, api.StrategyVersion version) {
    final strategy = widget.strategy;
    final me = widget.session.me;
    final review = version.review;
    final stopped = strategy.status == api.StrategyStatus.SUSPENDED || strategy.status == api.StrategyStatus.RETIRED;
    final inForce = version.isApproved && strategy.currentVersionId == version.strategyVersionId;
    final mayChoose = me != null && (me.canSetLimits || me.user.userId == strategy.createdBy);
    return [
      const Divider(height: 24),
      Wrap(
        spacing: 8,
        runSpacing: 4,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          Text(Strings.version(version.version), style: const TextStyle(fontWeight: FontWeight.w600)),
          _ApprovalChip(version, inForce: inForce),
        ],
      ),
      if (review != null) ...[
        const SizedBox(height: 4),
        Text(_reviewer(version, review)),
        Text(Strings.moment(review.decidedAt), style: Theme.of(context).textTheme.bodySmall),
        if (review.note case final note? when note.isNotEmpty) Text(note),
        if (version.isApproved && !inForce && !stopped && mayChoose)
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: TextButton(
              onPressed: _submission.busy ? null : () => _use(version),
              child: Text(Strings.useVersion(version.version)),
            ),
          ),
      ] else if (stopped)
        const Text(Strings.suspendedNoApproval)
      else if (me?.canReview(strategy, version) ?? false)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(
            onPressed: () => widget.onReview(version),
            child: Text(Strings.reviewVersion(version.version)),
          ),
        )
      else
        const Text(Strings.secondPersonApproves),
    ];
  }

  String _reviewer(api.StrategyVersion version, api.StrategyVersionReview review) {
    final mine = review.decidedBy == widget.session.me?.user.userId;
    if (version.reviewedBySomeoneElse) return mine ? Strings.reviewedByYou : Strings.reviewedBySecond;
    return mine ? Strings.ownReview : Strings.authorsReview;
  }
}

class _ApprovalChip extends StatelessWidget {
  const _ApprovalChip(this.version, {required this.inForce});

  final api.StrategyVersion version;
  final bool inForce;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    if (version.isApproved) {
      return StatusChip(inForce ? Strings.versionInForce : Strings.versionApproved, color: colors.positive);
    }
    return version.review?.status == api.StrategyVersionReviewStatusEnum.REJECTED
        ? StatusChip(Strings.versionRejected, color: colors.negative)
        : StatusChip(Strings.versionUndecided, color: colors.warning);
  }
}

/// Shows one version as it was saved, with its evidence, and records the decision on it.
/// Closes once the server has recorded it.
class VersionReviewScreen extends StatefulWidget {
  const VersionReviewScreen({super.key, required this.session, required this.versionId});

  final SessionController session;
  final String versionId;

  @override
  State<VersionReviewScreen> createState() => _VersionReviewScreenState();
}

class _VersionReviewScreenState extends State<VersionReviewScreen> {
  final _note = TextEditingController();
  late final _submission = Submission(widget.session);
  late final _detail = Loader(widget.session, () => widget.session.backend.strategyVersion(widget.versionId));

  @override
  void initState() {
    super.initState();
    _detail.load();
  }

  @override
  void dispose() {
    _note.dispose();
    _submission.dispose();
    _detail.dispose();
    super.dispose();
  }

  Future<void> _decide(api.StrategyVersion version, {required bool approve}) async {
    final note = _note.text.trim();
    final decided = await _submission.send(
      (version.specHash, approve, note),
      (key) => widget.session.backend.decideStrategyVersion(
        version.strategyVersionId,
        specHash: version.specHash,
        approve: approve,
        note: note,
        key: key,
      ),
    );
    if (mounted && decided != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.approval),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: _detail,
          builder: (context, _) {
            final detail = _detail.value?.$1;
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (detail != null)
                  Text(
                    '${detail.name}, ${Strings.version(detail.version.version)}',
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                LoaderCard<api.StrategyVersionDetail>(title: Strings.whatItDoes, loader: _detail, builder: _rules),
                if (detail != null) ...[
                  EvidenceCard(session: widget.session, strategyId: detail.strategyId, versions: [detail.version]),
                  const SizedBox(height: 16),
                  _decision(detail.version),
                ],
              ],
            );
          },
        ),
      ),
    ),
  );

  Widget _rules(BuildContext context, api.StrategyVersionDetail detail) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Text(detail.summary == null ? Strings.noVersionSummary : Strings.readableSummary(detail.summary!)),
      ExpansionTile(
        tilePadding: EdgeInsets.zero,
        title: const Text(Strings.savedRules),
        children: [for (final (path, value) in listRules(detail.version.spec)) ValueRow(path, value)],
      ),
      StrategyCode(detail.code),
    ],
  );

  Widget _decision(api.StrategyVersion version) => ListenableBuilder(
    listenable: _submission,
    builder: (context, _) {
      final busy = _submission.busy;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (version.createdBy == widget.session.me?.user.userId) const WarningNote(Strings.reviewingOwn),
          TextField(
            controller: _note,
            enabled: !busy,
            maxLength: 1000,
            minLines: 2,
            maxLines: 6,
            decoration: const InputDecoration(labelText: Strings.reviewNote, border: OutlineInputBorder()),
          ),
          const Text(Strings.decidedOnce),
          if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: busy ? null : () => _decide(version, approve: true),
            child: Text(Strings.approveVersion(version.version)),
          ),
          const SizedBox(height: 8),
          OutlinedButton(
            onPressed: busy ? null : () => _decide(version, approve: false),
            child: const Text(Strings.reject),
          ),
          TextButton(onPressed: busy ? null : () => Navigator.of(context).pop(), child: const Text(Strings.notNow)),
          if (busy) const LinearProgressIndicator(minHeight: 2),
        ],
      );
    },
  );
}
