import 'package:aadhi_contracts/api.dart' as api;

import '../session/session_controller.dart';
import 'authority.dart';

/// The limits a guided start runs under: those in force, or the careful ones that the same
/// confirmation sets first on an account that has none.
class StartLimits {
  const StartLimits({this.policy, this.suggestion});

  final api.RiskPolicy? policy;

  /// Null when limits are in force, and for a person who may not set any.
  final api.RiskLimitsSuggestion? suggestion;

  /// What the confirmation has to set before anything else.
  api.RiskLimits? get first => policy == null ? suggestion?.limits : null;

  api.Money? get largestOrder => policy?.limits.maxOrderNotional ?? first?.maxOrderNotional;

  /// Whether every order would be refused.
  bool get missing => policy == null && suggestion == null;

  /// Reads the limits of the account and, when there are none, asks for careful ones that leave
  /// room for an order of [amount]. Nothing is set.
  static Future<StartLimits> read(SessionController session, String accountId, {required String amount}) async {
    final policy = await session.forAccount(() => session.backend.riskPolicy(accountId));
    if (policy != null || !(session.me?.canSetLimits ?? false)) return StartLimits(policy: policy);
    return StartLimits(suggestion: await session.backend.suggestedLimits(accountId, amount: amount));
  }
}
