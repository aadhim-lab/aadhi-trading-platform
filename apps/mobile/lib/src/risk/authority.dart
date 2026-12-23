import 'package:aadhi_contracts/api.dart' as api;

/// What the server would allow. It enforces this itself; the screens use it only to
/// avoid offering what would be refused.
extension RiskAuthority on api.Me {
  /// Sets limits, approves mandates for others, stops the whole workspace and resumes.
  bool get canSetLimits =>
      membership.roles.contains(api.Role.TENANT_ADMIN) || membership.roles.contains(api.Role.RISK_OFFICER);

  /// Who may write and test strategies. The research service enforces this.
  bool get buildsStrategies => membership.roles.any(
    const {
      api.Role.RESEARCHER,
      api.Role.RETAIL_TRADER,
      api.Role.PORTFOLIO_MANAGER,
      api.Role.TRADER_OPERATOR,
      api.Role.TENANT_ADMIN,
      api.Role.STRATEGY_PUBLISHER,
    }.contains,
  );

  /// The control service enforces both of these.
  bool get managesPeople => membership.roles.contains(api.Role.TENANT_ADMIN);

  bool get readsAudit =>
      membership.roles.any(const {api.Role.TENANT_ADMIN, api.Role.RISK_OFFICER, api.Role.COMPLIANCE_OFFICER}.contains);

  bool canResume(api.Halt halt) =>
      halt.scope == api.HaltScope.PLATFORM ? membership.roles.contains(api.Role.PLATFORM_SUPPORT) : canSetLimits;

  /// A personal trader approves their own; an organisation needs a second person.
  bool canApprove(api.Mandate mandate) =>
      membership.roles.contains(api.Role.RETAIL_TRADER) || (canSetLimits && mandate.proposedBy != user.userId);
}
