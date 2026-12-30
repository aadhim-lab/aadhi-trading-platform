import 'package:aadhi_contracts/api.dart' as api;

import '../api/backend.dart';
import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';

/// Everything a strategy trades together. A plan from before rules version 4 names one
/// instrument only.
List<String> traded(api.GuidedStartCandidate candidate) {
  final together = candidate.instrumentIds;
  return together == null || together.isEmpty ? [candidate.instrumentId] : together.toList();
}

/// Only a strategy whose test ran can ever be named, so only those get a bot.
List<api.GuidedStartCandidate> mayBeNamed(api.GuidedStartPlan plan) => [
  for (final candidate in plan.candidates)
    if (candidate.backtestId != null) candidate,
];

/// A bot that was created and never started. One that stopped carries the reason.
bool neverStarted(api.Bot bot) =>
    bot.state == api.BotState.STOPPED && bot.stateReason == null && bot.lastDecisionAt == null;

/// The one confirmation of the autopilot, as the person's own steps in order: approve every
/// version they read, propose and approve one permission for all of them, turn the autopilot
/// on, then make and start one bot for each version. The autopilot is on before there is a bot,
/// because a bot of the plan is refused without it.
///
/// Bots that already exist are kept with their permission, so [run] also finishes a setup that
/// was cut off, also after the app was closed. A bot that ran before is never started here: a
/// person or the platform stopped it for a reason.
class AutopilotSteps {
  AutopilotSteps(this.session, {required this.account, required this.plan})
    : _submission = Submission(session),
      // Fixed once: a repeated request must be the same request.
      _until = _endOf(DateTime.now().toUtc().add(Duration(days: plan.limits.permissionDays)));

  final SessionController session;
  final api.Account account;

  final api.GuidedStartPlan plan;
  final Submission _submission;
  final DateTime _until;

  /// The permission of the bots. Kept, so that going on asks for no second one.
  api.Mandate? _mandate;

  /// Why the last [run] did not finish, or why one of its bots could not be started.
  ApiFailure? failure;

  static DateTime _endOf(DateTime day) => DateTime.utc(day.year, day.month, day.day, 23, 59, 59);

  void dispose() => _submission.dispose();

  /// Goes as far as it can; [failure] says what is left. Returns the plan with its autopilot
  /// once that is on, also when a later step failed.
  ///
  /// [first] are the limits of an account that had none; the same confirmation covers them.
  Future<api.GuidedStartPlan?> run({required bool allowPractice, api.RiskLimits? first}) async {
    final backend = session.backend;
    failure = null;

    if (first != null) {
      final set = await _submission.send(#limits, (key) {
        return backend.updateRiskPolicy(account.accountId, first, version: 0, key: key);
      });
      if (set == null) return _stopped(bots: 0);
    }

    final all = await _submission.send(#bots, (_) => backend.allBots(account.accountId));
    if (all == null) return _stopped(bots: 0);
    final had = [...all.where((bot) => bot.guidedStartId == plan.guidedStartId)];
    var bots = had.length;
    final candidates = mayBeNamed(plan);

    for (final candidate in candidates) {
      final id = candidate.strategyVersionId;
      final decided = await _submission.send(
        (#approveVersion, id, allowPractice),
        (key) => backend.decideStrategyVersion(
          id,
          // What is approved is what was tested and shown.
          specHash: candidate.specHash,
          approve: true,
          note: allowPractice
              ? Strings.autopilotPracticeNote
              : candidate.suitable ?? false
              ? Strings.guidedNote
              : Strings.autopilotNote,
          key: key,
        ),
      );
      if (decided == null) return _stopped(bots: bots);
    }

    final mandateId = had.firstOrNull?.mandateId ?? await _permission(all);
    if (mandateId == null) return _stopped(bots: bots);

    final on = await _submission.send((
      #turnOn,
      allowPractice,
    ), (key) => backend.turnOnAutopilot(plan.guidedStartId, allowPractice: allowPractice, key: key));
    if (on == null) return _stopped(bots: bots);

    for (final candidate in candidates) {
      final id = candidate.strategyVersionId;
      var bot = had.where((bot) => bot.strategyVersionId == id).firstOrNull;
      if (bot == null) {
        bot = await _submission.send((
          #make,
          id,
          mandateId,
          allowPractice,
        ), (key) => backend.createBot(_botFrom(candidate, mandateId, allowPractice: allowPractice), key: key));
        if (bot == null) {
          await _stopped(bots: bots);
          return on;
        }
        bots++;
      }
      if (!neverStarted(bot)) continue;
      final botId = bot.botId;
      final started = await _submission.send((#start, botId), (key) => backend.controlBot(botId, 'start', key: key));
      // One bot that cannot be started does not keep the others from starting.
      if (started == null) failure ??= _submission.failure;
    }
    return on;
  }

  /// An approved permission with these exact terms, or null when a request failed. One from an
  /// earlier visit that no bot uses yet is taken, not doubled.
  Future<String?> _permission(List<api.Bot> bots) async {
    final backend = session.backend;
    if (_mandate == null) {
      final held = await _submission.send(#mandates, (_) => backend.mandates(account.accountId));
      if (held == null) return null;
      _mandate = held
          .where(
            (m) =>
                m.status == api.MandateStatusEnum.APPROVED &&
                _sameTerms(m.terms, _terms) &&
                !bots.any((bot) => bot.mandateId == m.mandateId),
          )
          .firstOrNull;
    }
    _mandate ??= await _submission.send(#propose, (key) => backend.proposeMandate(_terms, key: key));
    final mandate = _mandate;
    if (mandate == null) return null;
    if (mandate.status == api.MandateStatusEnum.PROPOSED) {
      final approved = await _submission.send((
        #approve,
        mandate.mandateId,
      ), (key) => backend.approveMandate(mandate.mandateId, key: key));
      if (approved == null) return null;
      _mandate = approved;
    }
    return mandate.mandateId;
  }

  /// A refusal leaves no permission without a bot. A lost connection leaves the outcome open:
  /// the same requests settle it.
  Future<Null> _stopped({required int bots}) async {
    failure = _submission.failure;
    final mandate = _mandate;
    if (failure == null || failure!.isOutcomeUnknown || bots > 0 || mandate == null) return;
    if (mandate.status != api.MandateStatusEnum.APPROVED) return;
    _mandate = null;
    await _submission.send((
      #revoke,
      mandate.mandateId,
    ), (key) => session.backend.revokeMandate(mandate.mandateId, key: key));
  }

  /// The limits go on exactly as the server set them, for all bots together.
  late final api.MandateCreate _terms = api.MandateCreate(
    accountId: account.accountId,
    strategyVersionIds: [for (final candidate in mayBeNamed(plan)) candidate.strategyVersionId],
    instrumentIds: {for (final candidate in mayBeNamed(plan)) ...traded(candidate)}.toList(),
    mode: api.ExecutionMode.PAPER,
    maxCapital: plan.limits.capital,
    maxLoss: plan.limits.lossLimit,
    expiresAt: _until,
  );

  /// The order of the lists has no meaning.
  static bool _sameTerms(api.MandateCreate one, api.MandateCreate other) =>
      one.accountId == other.accountId &&
      one.mode == other.mode &&
      one.maxCapital == other.maxCapital &&
      one.maxLoss == other.maxLoss &&
      one.expiresAt.isAtSameMomentAs(other.expiresAt) &&
      _sameItems(one.strategyVersionIds, other.strategyVersionIds) &&
      _sameItems(one.instrumentIds, other.instrumentIds);

  static bool _sameItems(List<String> one, List<String> other) =>
      one.length == other.length && one.toSet().containsAll(other);

  api.BotCreate _botFrom(api.GuidedStartCandidate candidate, String mandateId, {required bool allowPractice}) =>
      api.BotCreate(
        name: Strings.autopilotBotName(candidate.title, candidate.symbol, practice: allowPractice),
        accountId: account.accountId,
        strategyVersionId: candidate.strategyVersionId,
        mandateId: mandateId,
        instrumentIds: traded(candidate),
        guidedStartId: plan.guidedStartId,
        schedule: api.BotSchedule(
          kind: candidate.market == api.GuidedMarket.SHARES
              ? api.BotScheduleKindEnum.MARKET_HOURS
              : api.BotScheduleKindEnum.CONTINUOUS,
        ),
        parameters: {
          'capital': {'amount': plan.limits.botCapital.amount, 'currency': plan.limits.botCapital.currency},
        },
      );
}
