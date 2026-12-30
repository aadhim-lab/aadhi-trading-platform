import 'package:aadhi_contracts/api.dart' as api;

import '../api/loader.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import 'guided_autopilot.dart' show traded;

/// Where the steps after a guided start's confirmation stand.
enum GuidedSteps { notStarted, waiting, rejected, changed, started }

/// Takes the steps between a confirmed candidate and its running bot. Each is an operation a
/// person could also use on its own: approve the version, propose and approve the permission,
/// make the bot, start it.
///
/// Every step first reads whether it was already done, so after a failure, or once a second
/// person has decided, [run] goes on where it stopped and nothing is made twice.
class GuidedStartSteps {
  GuidedStartSteps(
    this.session, {
    required this.account,
    required this.plan,
    required this.candidate,
    this.practice = false,
  }) : submission = Submission(session),
       // Fixed once: a repeated request must be the same request.
       _until = DateTime.now().toUtc().add(Duration(days: plan.limits.permissionDays));

  final SessionController session;
  final api.Account account;
  final api.GuidedStartPlan plan;
  final api.GuidedStartCandidate candidate;

  /// The rules did not pass their test and the person chose to run them as practice.
  final bool practice;
  final Submission submission;
  final DateTime _until;

  GuidedSteps state = GuidedSteps.notStarted;
  api.Mandate? _mandate;
  api.Bot? _bot;

  /// The bot once it exists, also when starting it failed.
  api.Bot? get bot => _bot;

  void dispose() => submission.dispose();

  /// Goes as far as this person may. Returns null when a request failed; see [submission].
  ///
  /// [first] are the limits of an account that had none; the same confirmation covers them.
  Future<GuidedSteps?> run({required String botName, api.RiskLimits? first}) async {
    if (first != null) {
      final set = await submission.send(#limits, (key) {
        return session.backend.updateRiskPolicy(account.accountId, first, version: 0, key: key);
      });
      if (set == null) return null;
    }
    final next = await _run(botName);
    if (next != null) state = next;
    return next;
  }

  Future<GuidedSteps?> _run(String botName) async {
    final backend = session.backend;
    final versionId = candidate.strategyVersionId;
    final me = session.me;
    if (me == null) return null;

    final strategy = await submission.send(#read, (_) => backend.strategy(candidate.strategyId));
    if (strategy == null) return null;
    final version = strategy.versions.where((v) => v.strategyVersionId == versionId).firstOrNull;
    // What is approved is what was tested and shown.
    if (version == null || version.specHash != candidate.specHash) return GuidedSteps.changed;
    if (version.review?.status == api.StrategyVersionReviewStatusEnum.REJECTED) return GuidedSteps.rejected;

    var approved = version.isApproved;
    if (!approved && me.canReview(strategy, version)) {
      final decided = await submission.send(
        #approveVersion,
        (key) => backend.decideStrategyVersion(
          versionId,
          specHash: candidate.specHash,
          approve: true,
          note: practice ? Strings.guidedPracticeNote : Strings.guidedNote,
          key: key,
        ),
      );
      if (decided == null) return null;
      approved = true;
    }

    // Asked for even while the version waits, so that a second person can decide both at once.
    final held = _mandate;
    var mandate = held == null
        ? await submission.send(#propose, (key) => backend.proposeMandate(_terms, key: key))
        : await submission.send(
            #readMandate,
            (_) async =>
                (await backend.mandates(account.accountId))
                    .firstWhere((m) => m.mandateId == held.mandateId, orElse: () => held),
          );
    if (mandate == null) return null;
    _mandate = mandate;
    if (mandate.status == api.MandateStatusEnum.PROPOSED && me.canApprove(mandate)) {
      final id = mandate.mandateId;
      mandate = await submission.send(#approveMandate, (key) => backend.approveMandate(id, key: key));
      if (mandate == null) return null;
      _mandate = mandate;
    }
    if (mandate.status != api.MandateStatusEnum.APPROVED && mandate.status != api.MandateStatusEnum.PROPOSED) {
      return GuidedSteps.rejected;
    }
    if (!approved || mandate.status != api.MandateStatusEnum.APPROVED) return GuidedSteps.waiting;

    final made = _bot ??= await submission.send(#make, (key) => backend.createBot(_botFrom(botName), key: key));
    if (made == null) return null;
    final started = await submission.send(#start, (key) => backend.controlBot(made.botId, 'start', key: key));
    if (started == null) return null;
    _bot = started;
    return GuidedSteps.started;
  }

  /// The limits go on exactly as the server set them. The bot's own budget is a little below the
  /// permission, so that its first full buy passes the risk check.
  api.MandateCreate get _terms => api.MandateCreate(
    accountId: account.accountId,
    strategyVersionIds: [candidate.strategyVersionId],
    instrumentIds: traded(candidate),
    mode: api.ExecutionMode.PAPER,
    maxCapital: plan.limits.capital,
    maxLoss: plan.limits.lossLimit,
    expiresAt: _until,
  );

  api.BotCreate _botFrom(String name) => api.BotCreate(
    name: name,
    accountId: account.accountId,
    strategyVersionId: candidate.strategyVersionId,
    mandateId: _mandate!.mandateId,
    instrumentIds: traded(candidate),
    schedule: api.BotSchedule(
      kind: candidate.market == api.GuidedMarket.CRYPTO_SPOT
          ? api.BotScheduleKindEnum.CONTINUOUS
          : api.BotScheduleKindEnum.MARKET_HOURS,
    ),
    parameters: {
      'capital': {'amount': plan.limits.botCapital.amount, 'currency': plan.limits.botCapital.currency},
    },
  );
}
