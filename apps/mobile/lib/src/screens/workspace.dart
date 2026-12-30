import 'dart:io' show HttpStatus;

import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../session/screen_counter.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../imports/tradebook_picker.dart';
import '../risk/authority.dart';
import 'alerts.dart';
import 'assistant.dart';
import 'audit.dart';
import 'bots.dart';
import 'careful_limits.dart';
import 'change_password.dart';
import 'costs.dart';
import 'eligibility.dart';
import 'emergency_stop.dart';
import 'guided_autopilot.dart';
import 'import_trades.dart';
import 'markets.dart';
import 'new_account.dart';
import 'next_steps.dart';
import 'opportunities.dart';
import 'orders.dart';
import 'people.dart';
import 'portfolio.dart';
import 'reports.dart';
import 'risk.dart';
import 'strategies.dart';
import 'trade.dart';
import 'usage.dart';
import 'user_guide.dart';

/// The signed-in app: the simulated strip, the current section, and the navigation bar.
///
/// Sections are added here as each backend service lands. A section is only listed once it
/// shows real answers from the server.
class Workspace extends StatefulWidget {
  const Workspace({super.key, required this.session, required this.picker, required this.desk});

  final SessionController session;
  final TradebookPicker picker;
  final OrderDesk desk;

  @override
  State<Workspace> createState() => _WorkspaceState();
}

class _WorkspaceState extends State<Workspace> {
  static const _titles = [Strings.home, Strings.markets, Strings.trade, Strings.portfolio, Strings.more];

  final _tradeSection = GlobalKey<TradeSectionState>();
  int _index = 0;

  /// Raised when an import changed the accounts, so the portfolio starts afresh.
  int _revision = 0;
  String? _portfolioAccount;

  /// The names under which opened sections may be counted. A section without one is not.
  static const _names = {
    Strings.home: api.ProductScreen.HOME,
    Strings.markets: api.ProductScreen.MARKETS,
    Strings.trade: api.ProductScreen.TRADE,
    Strings.portfolio: api.ProductScreen.PORTFOLIO,
    Strings.accounts: api.ProductScreen.ACCOUNTS,
    Strings.alerts: api.ProductScreen.ALERTS,
    Strings.risk: api.ProductScreen.RISK,
    Strings.strategies: api.ProductScreen.STRATEGIES,
    Strings.bots: api.ProductScreen.BOTS,
    Strings.opportunities: api.ProductScreen.OPPORTUNITIES,
    Strings.costs: api.ProductScreen.COSTS,
    Strings.assistant: api.ProductScreen.ASSISTANT,
    Strings.reports: api.ProductScreen.REPORTS,
    Strings.people: api.ProductScreen.PEOPLE,
    Strings.audit: api.ProductScreen.AUDIT,
    Strings.settings: api.ProductScreen.SETTINGS,
    Strings.userGuide: api.ProductScreen.GUIDE,
  };

  @override
  void initState() {
    super.initState();
    _count(_titles[_index]);
  }

  void _count(String section) {
    if (_names[section] case final name?) widget.session.screens.opened(name);
  }

  void _show(int index) {
    if (index == _index) return;
    setState(() => _index = index);
    _count(_titles[index]);
  }

  void _go(String section) => _show(_titles.indexOf(section));

  Future<void> _push(String section, Widget screen) {
    _count(section);
    return Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));
  }

  Future<void> _open(String title, Widget child) =>
      _push(title, SectionScreen(title: title, session: widget.session, child: child));

  void _openRisk() => _open(Strings.risk, RiskSection(session: widget.session));

  void _openGuide() => _open(Strings.userGuide, const UserGuideSection());

  void _openAssistant() => _open(Strings.assistant, AssistantSection(session: widget.session));

  Future<void> _openHelp() => Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) =>
          NextStepsScreen(session: widget.session, onStep: _takeStep, onAssistant: _openAssistant, onGuide: _openGuide),
    ),
  );

  /// Opens where a step is done. Every act there is the person's own, with its usual checks.
  Future<void> _takeStep(api.NextStep step, String? accountId) async {
    final session = widget.session;
    final subject = step.subjectId;
    Future<void> show(Widget screen) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));
    switch (step.action) {
      case 'GUIDED_START':
        await openGuidedStart(context, session);
      case 'OPEN_GUIDED_START' when subject != null && accountId != null:
        await show(BotAutopilotScreen(session: session, accountId: accountId, guidedStartId: subject));
      case 'SET_LIMITS' when accountId != null:
        await show(CarefulLimitsScreen(session: session, accountId: accountId, onOpenRisk: _openRisk));
      case 'OPEN_BOT' when subject != null:
        await show(BotScreen(session: session, botId: subject));
      case 'OPEN_ORDER' when subject != null:
        await show(OrderScreen(session: session, orderId: subject));
      case 'OPEN_ORDERS':
        Navigator.of(context).popUntil((route) => route.isFirst);
        _go(Strings.trade);
      case 'OPEN_PORTFOLIO' when accountId != null:
        _openPortfolio(accountId);
      case 'OPEN_RISK':
        await _open(Strings.risk, RiskSection(session: session));
    }
  }

  void _openBots() => _open(Strings.bots, BotsSection(session: widget.session));

  Future<void> _openAlerts() => _open(
    Strings.alerts,
    AlertsSection(
      session: widget.session,
      onOpenRisk: _openRisk,
      onOpenBots: _openBots,
      onOpenPortfolio: _openPortfolio,
    ),
  );

  Future<void> _tradeInstrument(api.Instrument instrument) async {
    Navigator.of(context).popUntil((route) => route.isFirst);
    _go(Strings.trade);
    await _tradeSection.currentState?.newOrder(instrument.instrumentId);
  }

  void _imported(ImportOutcome result) {
    setState(() {
      _revision++;
      _portfolioAccount = result.accountId;
    });
    if (result.openPortfolio) _showPortfolio();
  }

  void _openPortfolio(String accountId) {
    setState(() {
      _revision++;
      _portfolioAccount = accountId;
    });
    _showPortfolio();
  }

  void _showPortfolio() {
    Navigator.of(context).popUntil((route) => route.isFirst);
    _go(Strings.portfolio);
  }

  @override
  Widget build(BuildContext context) {
    final session = widget.session;
    final section = _titles[_index];
    return Scaffold(
      appBar: AppBar(
        leading: const Padding(padding: EdgeInsets.all(12), child: BrandLogo(markOnly: true)),
        title: Text(section),
        actions: [
          IconButton(icon: const Icon(Icons.help_outline), tooltip: Strings.nextSteps, onPressed: _openHelp),
          AlertsAction(session: session, onOpen: _openAlerts),
          EmergencyStopAction(session: session),
        ],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: IndexedStack(
          index: _index,
          children: [
            HomeSection(session: session, active: section == Strings.home, onGuide: _openGuide, onStep: _takeStep),
            MarketsSection(session: session, onTrade: _tradeInstrument),
            TradeSection(
              key: _tradeSection,
              session: session,
              desk: widget.desk,
              active: section == Strings.trade,
              onOpenRisk: _openRisk,
            ),
            PortfolioSection(
              key: ValueKey('portfolio-$_revision'),
              session: session,
              accountId: _portfolioAccount,
              active: section == Strings.portfolio,
            ),
            _MoreSection(
              onAccounts: () => _push(
                Strings.accounts,
                AccountsScreen(session: session, picker: widget.picker, onImported: _imported),
              ),
              onRisk: _openRisk,
              onStrategies: () => _open(Strings.strategies, StrategiesSection(session: session)),
              onBots: _openBots,
              onOpportunities: () => _open(Strings.opportunities, OpportunitiesSection(session: session)),
              onCosts: () => _open(Strings.costs, CostsSection(session: session)),
              onAssistant: _openAssistant,
              onReports: () => _open(Strings.reports, ReportsSection(session: session)),
              onPeople: (session.me?.managesPeople ?? false)
                  ? () => _open(Strings.people, PeopleSection(session: session))
                  : null,
              onAudit: (session.me?.readsAudit ?? false)
                  ? () => _open(Strings.audit, AuditSection(session: session))
                  : null,
              onUsage: (session.me?.readsAudit ?? false)
                  ? () => _open(Strings.usage, UsageSection(session: session))
                  : null,
              onEligibility: () => _open(Strings.eligibility, EligibilitySection(session: session)),
              onGuide: _openGuide,
              onSettings: () => _open(
                Strings.settings,
                ListenableBuilder(
                  listenable: session,
                  builder: (_, _) => SettingsSection(session: session),
                ),
              ),
            ),
          ],
        ),
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _index,
        onDestinationSelected: _show,
        destinations: const [
          NavigationDestination(icon: Icon(Icons.home_outlined), selectedIcon: Icon(Icons.home), label: Strings.home),
          NavigationDestination(
            icon: Icon(Icons.candlestick_chart_outlined),
            selectedIcon: Icon(Icons.candlestick_chart),
            label: Strings.markets,
          ),
          NavigationDestination(icon: Icon(Icons.swap_horiz), label: Strings.trade),
          NavigationDestination(
            icon: Icon(Icons.pie_chart_outline),
            selectedIcon: Icon(Icons.pie_chart),
            label: Strings.portfolio,
          ),
          NavigationDestination(icon: Icon(Icons.more_horiz), label: Strings.more),
        ],
      ),
    );
  }
}

/// A section opened on top of the workspace, with the strip and the emergency stop.
class SectionScreen extends StatelessWidget {
  const SectionScreen({super.key, required this.title, required this.session, required this.child});

  final String title;
  final SessionController session;
  final Widget child;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(title),
      actions: [EmergencyStopAction(session: session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(child: child),
  );
}

/// The sections that do not fit the navigation bar, as on the web app's phone layout.
class _MoreSection extends StatelessWidget {
  const _MoreSection({
    required this.onAccounts,
    required this.onRisk,
    required this.onStrategies,
    required this.onBots,
    required this.onOpportunities,
    required this.onCosts,
    required this.onAssistant,
    required this.onReports,
    required this.onPeople,
    required this.onAudit,
    required this.onUsage,
    required this.onEligibility,
    required this.onGuide,
    required this.onSettings,
  });

  final VoidCallback onAccounts;
  final VoidCallback onRisk;
  final VoidCallback onStrategies;
  final VoidCallback onBots;
  final VoidCallback onOpportunities;
  final VoidCallback onCosts;
  final VoidCallback onAssistant;
  final VoidCallback onReports;

  /// Null for a person whose roles do not include it.
  final VoidCallback? onPeople;
  final VoidCallback? onAudit;
  final VoidCallback? onUsage;
  final VoidCallback onEligibility;
  final VoidCallback onGuide;
  final VoidCallback onSettings;

  @override
  Widget build(BuildContext context) => ListView(
    children: [
      for (final (icon, label, open) in [
        (Icons.account_balance_wallet_outlined, Strings.accounts, onAccounts),
        (Icons.shield_outlined, Strings.risk, onRisk),
        (Icons.account_tree_outlined, Strings.strategies, onStrategies),
        (Icons.smart_toy_outlined, Strings.bots, onBots),
        (Icons.lightbulb_outline, Strings.opportunities, onOpportunities),
        (Icons.receipt_long_outlined, Strings.costs, onCosts),
        (Icons.question_answer_outlined, Strings.assistant, onAssistant),
        (Icons.description_outlined, Strings.reports, onReports),
        (Icons.people_outline, Strings.people, onPeople),
        (Icons.history_edu_outlined, Strings.audit, onAudit),
        (Icons.bar_chart, Strings.usage, onUsage),
        (Icons.rule, Strings.eligibility, onEligibility),
        (Icons.menu_book_outlined, Strings.userGuide, onGuide),
        (Icons.settings_outlined, Strings.settings, onSettings),
      ])
        if (open != null)
          ListTile(leading: Icon(icon), title: Text(label), trailing: const Icon(Icons.chevron_right), onTap: open),
    ],
  );
}

/// The accounts, and importing trades into one of them.
class AccountsScreen extends StatefulWidget {
  const AccountsScreen({super.key, required this.session, required this.picker, required this.onImported});

  final SessionController session;
  final TradebookPicker picker;
  final ValueChanged<ImportOutcome> onImported;

  @override
  State<AccountsScreen> createState() => _AccountsScreenState();
}

class _AccountsScreenState extends State<AccountsScreen> {
  int _revision = 0;

  Future<void> _newAccount() async {
    final account = await openNewPaperAccount(context, widget.session);
    if (mounted && account != null) setState(() => _revision++);
  }

  Future<void> _importTrades() async {
    final result = await Navigator.of(context).push(
      MaterialPageRoute<ImportOutcome>(
        builder: (_) => ImportTradesScreen(session: widget.session, picker: widget.picker),
      ),
    );
    if (!mounted || result == null) return;
    setState(() => _revision++);
    widget.onImported(result);
  }

  @override
  Widget build(BuildContext context) => SectionScreen(
    title: Strings.accounts,
    session: widget.session,
    child: AccountsSection(
      key: ValueKey(_revision),
      session: widget.session,
      onImport: _importTrades,
      onNewAccount: _newAccount,
    ),
  );
}

class _SectionTitle extends StatelessWidget {
  const _SectionTitle(this.text);

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.fromLTRB(4, 24, 4, 8),
    child: Text(text, style: Theme.of(context).textTheme.titleSmall),
  );
}

class HomeSection extends StatelessWidget {
  const HomeSection({
    super.key,
    required this.session,
    required this.active,
    required this.onGuide,
    required this.onStep,
  });

  final SessionController session;
  final bool active;
  final OnStep onStep;
  final VoidCallback onGuide;

  @override
  Widget build(BuildContext context) {
    final me = session.me;
    if (me == null) return const SizedBox.shrink();
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    return RefreshIndicator(
      onRefresh: session.refresh,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (session.failure != null) FailureView(failure: session.failure!, compact: true),
          Text(me.user.displayName, style: theme.textTheme.headlineSmall),
          Text('${Strings.workspace}: ${me.tenant.name}', style: theme.textTheme.bodyMedium),
          const SizedBox(height: 16),
          NextStepsCard(session: session, active: active, onStep: onStep),
          Card(
            child: ListTile(
              leading: Icon(
                me.liveTradingEnabled ? Icons.warning_amber : Icons.shield_outlined,
                color: me.liveTradingEnabled ? colors.warning : colors.positive,
              ),
              title: Text(me.liveTradingEnabled ? Strings.liveTradingOn : Strings.liveTradingOff),
              subtitle: me.liveTradingEnabled ? null : const Text(Strings.liveTradingOffDetail),
            ),
          ),
          const SizedBox(height: 8),
          Card(
            child: ListTile(
              leading: const Icon(Icons.tune),
              title: const Text(Strings.mode),
              subtitle: Text(Strings.modeName(me.modeCeiling)),
            ),
          ),
          const SizedBox(height: 8),
          Card(
            child: ListTile(
              leading: const Icon(Icons.menu_book_outlined),
              title: const Text(Strings.userGuide),
              subtitle: const Text(Strings.userGuideHint),
              trailing: const Icon(Icons.chevron_right),
              onTap: onGuide,
            ),
          ),
          const _SectionTitle(Strings.whatIsAvailable),
          if (me.surfaces.isEmpty)
            const Padding(padding: EdgeInsets.all(4), child: Text(Strings.nothingListed))
          else
            Card(
              child: Column(
                children: [
                  for (final surface in me.surfaces)
                    ListTile(
                      dense: true,
                      leading: Icon(
                        surface.enabled ? Icons.check_circle_outline : Icons.remove_circle_outline,
                        color: surface.enabled ? colors.positive : theme.colorScheme.onSurfaceVariant,
                      ),
                      title: Text(Strings.humanise(surface.surface)),
                      subtitle: Text(
                        surface.enabled
                            ? Strings.available
                            : [
                                Strings.notAvailableYet,
                                if (surface.reasonCode != null) Strings.humanise(surface.reasonCode!),
                              ].join(' · '),
                      ),
                    ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

class AccountsSection extends StatefulWidget {
  const AccountsSection({super.key, required this.session, required this.onImport, required this.onNewAccount});

  final SessionController session;
  final VoidCallback onNewAccount;
  final VoidCallback onImport;

  @override
  State<AccountsSection> createState() => _AccountsSectionState();
}

class _AccountsSectionState extends State<AccountsSection> {
  final List<api.Account> _accounts = [];
  String? _nextCursor;
  ApiFailure? _failure;
  bool _loading = true;

  @override
  void initState() {
    super.initState();
    _load(reset: true);
  }

  Future<void> _load({required bool reset}) async {
    setState(() {
      _loading = true;
      _failure = null;
    });
    try {
      final page = await widget.session.backend.accounts(cursor: reset ? null : _nextCursor);
      if (!mounted) return;
      setState(() {
        if (reset) _accounts.clear();
        _accounts.addAll(page.items);
        _nextCursor = page.nextCursor;
        _loading = false;
      });
    } on ApiFailure catch (failure) {
      widget.session.reportFailure(failure);
      if (!mounted) return;
      setState(() {
        _failure = failure;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    if (_loading && _accounts.isEmpty) return const Center(child: CircularProgressIndicator());
    if (_failure != null && _accounts.isEmpty) {
      return Center(
        child: FailureView(failure: _failure!, onRetry: () => _load(reset: true)),
      );
    }
    return RefreshIndicator(
      onRefresh: () => _load(reset: true),
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (widget.session.me?.canOpenAccounts ?? false) ...[
            FilledButton.icon(
              onPressed: widget.onNewAccount,
              icon: const Icon(Icons.add),
              label: const Text(Strings.newPaperAccount),
            ),
            const SizedBox(height: 8),
          ],
          OutlinedButton.icon(
            onPressed: widget.onImport,
            icon: const Icon(Icons.upload_file),
            label: const Text(Strings.importTrades),
          ),
          const SizedBox(height: 12),
          if (_accounts.isEmpty) ...[
            const SizedBox(height: 48),
            Icon(Icons.account_balance_wallet_outlined, size: 40, color: theme.colorScheme.onSurfaceVariant),
            const SizedBox(height: 12),
            Text(Strings.noAccounts, style: theme.textTheme.titleMedium, textAlign: TextAlign.center),
            const Text(Strings.noAccountsDetail, textAlign: TextAlign.center),
          ],
          for (final account in _accounts)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Card(
                child: FigureTile(
                  title: Text(account.name),
                  subtitle: Text(
                    [
                      Strings.accountKind(account.kind),
                      account.baseCurrency,
                      Strings.modeName(account.mode),
                      Strings.humanise(account.status.toString()),
                    ].join(' · '),
                  ),
                  figures: account.simulated ? const SimulatedBadge() : null,
                ),
              ),
            ),
          if (_failure != null) FailureView(failure: _failure!, compact: true),
          if (_nextCursor != null)
            TextButton(onPressed: _loading ? null : () => _load(reset: false), child: const Text(Strings.loadMore)),
        ],
      ),
    );
  }
}

class SettingsSection extends StatefulWidget {
  const SettingsSection({super.key, required this.session});

  final SessionController session;

  @override
  State<SettingsSection> createState() => _SettingsSectionState();
}

class _SettingsSectionState extends State<SettingsSection> {
  late final Future<bool> _canLock = widget.session.canUseAppLock();

  @override
  void initState() {
    super.initState();
    // It may have been changed on another device.
    widget.session.screens.load();
  }

  @override
  Widget build(BuildContext context) {
    final session = widget.session;
    final me = session.me;
    final brand = BrandScope.of(context);
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Card(
          child: FutureBuilder<bool>(
            future: _canLock,
            builder: (context, snapshot) {
              final canLock = snapshot.data ?? false;
              return SwitchListTile(
                secondary: const Icon(Icons.fingerprint),
                title: const Text(Strings.appLock),
                subtitle: Text(
                  canLock || snapshot.connectionState != ConnectionState.done
                      ? Strings.appLockDetail
                      : Strings.appLockUnavailable,
                ),
                value: session.appLockEnabled,
                onChanged: canLock
                    ? (enabled) => session.setAppLock(
                        enabled: enabled,
                        reason: enabled ? Strings.appLockOnReason : Strings.appLockOffReason,
                      )
                    : null,
              );
            },
          ),
        ),
        if (me != null) ...[
          const _SectionTitle(Strings.signedInAs),
          Card(
            child: Column(
              children: [
                ListTile(
                  leading: const Icon(Icons.person_outline),
                  title: Text(me.user.displayName),
                  subtitle: me.user.email == null ? null : Text(me.user.email!),
                ),
                ListTile(
                  leading: const Icon(Icons.apartment),
                  title: const Text(Strings.workspace),
                  subtitle: Text(me.tenant.name),
                ),
                ListTile(
                  leading: const Icon(Icons.badge_outlined),
                  title: const Text(Strings.roles),
                  subtitle: Text(me.membership.roles.map((role) => Strings.role(role)).join(', ')),
                ),
                ListTile(
                  leading: const Icon(Icons.password),
                  title: const Text(Strings.changePassword),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: () =>
                      Navigator.of(context)
                          .push(MaterialPageRoute<void>(builder: (_) => ChangePasswordScreen(session: session))),
                ),
              ],
            ),
          ),
        ],
        const _SectionTitle(Strings.privacy),
        _CountingChoice(session.screens),
        const _SectionTitle(Strings.about),
        Card(
          child: Column(
            children: [
              ListTile(title: Text(brand.productName), subtitle: Text(brand.companyName)),
              ListTile(title: const Text(Strings.server), subtitle: Text(session.backend.baseUrl)),
            ],
          ),
        ),
        const SizedBox(height: 16),
        const LegalNotice(),
        const SizedBox(height: 16),
        OutlinedButton.icon(
          onPressed: session.signOut,
          icon: const Icon(Icons.logout),
          label: const Text(Strings.signOut),
        ),
      ],
    );
  }
}

/// The person's own switch for counting opened screens, with the server's notice in full.
class _CountingChoice extends StatelessWidget {
  const _CountingChoice(this.screens);

  final ScreenCounter screens;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([screens, screens.change]),
    builder: (context, _) {
      final choice = screens.choice;
      final refused = screens.change.failure;
      final busy = screens.change.busy;
      return Card(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (refused != null)
              refused.status == HttpStatus.conflict
                  ? const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 16),
                      child: WarningNote(Strings.noticeChanged),
                    )
                  : FailureView(failure: refused, compact: true),
            if (choice != null)
              SwitchListTile(
                secondary: const Icon(Icons.insights),
                title: const Text(Strings.countScreens),
                subtitle: Text(choice.notice),
                value: choice.allowed,
                onChanged: busy ? null : (allowed) => screens.choose(allowed: allowed),
              )
            else if (screens.failure != null)
              FailureView(failure: screens.failure!, onRetry: screens.load, compact: true),
            if (busy || (choice == null && screens.failure == null)) const LinearProgressIndicator(minHeight: 2),
          ],
        ),
      );
    },
  );
}
