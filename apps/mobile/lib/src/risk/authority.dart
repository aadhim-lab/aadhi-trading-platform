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

  /// In a personal workspace the one person decides everything.
  bool get decidesAlone => membership.roles.contains(api.Role.RETAIL_TRADER);

  /// A personal trader approves their own; an organisation needs a second person.
  bool canApprove(api.Mandate mandate) => decidesAlone || (canSetLimits && mandate.proposedBy != user.userId);

  /// In a personal workspace the one person reviews their own; an organisation needs a second
  /// person, and whoever saved the same rules before is an author too. The research service
  /// enforces this.
  bool canReview(api.Strategy strategy, api.StrategyVersion version) =>
      decidesAlone ||
      (canSetLimits && !strategy.versions.any((v) => v.specHash == version.specHash && v.createdBy == user.userId));
}

/// What the one decision on a version means.
extension VersionApproval on api.StrategyVersion {
  /// An approval counts only for exactly the rules this version holds.
  bool get isApproved => review?.status == api.StrategyVersionReviewStatusEnum.APPROVED && review?.specHash == specHash;

  /// Whether somebody other than the author decided. A person's review of their own work is
  /// never shown as an independent one.
  bool get reviewedBySomeoneElse => (review?.independent ?? false) && review?.decidedBy != createdBy;
}
