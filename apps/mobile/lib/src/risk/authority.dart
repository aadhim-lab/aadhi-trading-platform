import 'package:aadhi_contracts/api.dart' as api;

/// What the risk service would allow. It enforces this itself; the screens use it only to
/// avoid offering what would be refused.
extension RiskAuthority on api.Me {
  /// Sets limits, approves mandates for others, stops the whole workspace and resumes.
  bool get canSetLimits =>
      membership.roles.contains(api.Role.TENANT_ADMIN) || membership.roles.contains(api.Role.RISK_OFFICER);

  bool canResume(api.Halt halt) =>
      halt.scope == api.HaltScope.PLATFORM ? membership.roles.contains(api.Role.PLATFORM_SUPPORT) : canSetLimits;

  /// A personal trader approves their own; an organisation needs a second person.
  bool canApprove(api.Mandate mandate) =>
      membership.roles.contains(api.Role.RETAIL_TRADER) || (canSetLimits && mandate.proposedBy != user.userId);
}
