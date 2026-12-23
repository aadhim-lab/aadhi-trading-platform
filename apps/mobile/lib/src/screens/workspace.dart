import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../imports/tradebook_picker.dart';
import 'emergency_stop.dart';
import 'import_trades.dart';
import 'markets.dart';
import 'portfolio.dart';
import 'risk.dart';

/// The signed-in app: the simulated strip, the current section, and the navigation bar.
///
/// Sections are added here as each backend service lands. A section is only listed once it
/// shows real answers from the server.
class Workspace extends StatefulWidget {
  const Workspace({super.key, required this.session, required this.picker});

  final SessionController session;
  final TradebookPicker picker;

  @override
  State<Workspace> createState() => _WorkspaceState();
}

class _WorkspaceState extends State<Workspace> {
  int _index = 0;

  /// Raised when an import changed the accounts, so the sections that list them start afresh.
  int _revision = 0;
  String? _portfolioAccount;

  Future<void> _importTrades() async {
    final result = await Navigator.of(context).push(
      MaterialPageRoute<ImportOutcome>(
        builder: (_) => ImportTradesScreen(session: widget.session, picker: widget.picker),
      ),
    );
    if (!mounted || result == null) return;
    setState(() {
      _revision++;
      _portfolioAccount = result.accountId;
      if (result.openPortfolio) _index = _titles.indexOf(Strings.portfolio);
    });
  }

  static const _titles = [Strings.home, Strings.markets, Strings.portfolio, Strings.risk, Strings.accounts];

  @override
  Widget build(BuildContext context) {
    final session = widget.session;
    return Scaffold(
      appBar: AppBar(
        leading: const Padding(padding: EdgeInsets.all(12), child: BrandLogo(markOnly: true)),
        title: Text(_titles[_index]),
        actions: [
          EmergencyStopAction(session: session),
          IconButton(
            icon: const Icon(Icons.settings_outlined),
            tooltip: Strings.settings,
            onPressed: () =>
                Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => SettingsScreen(session: session))),
          ),
        ],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: IndexedStack(
          index: _index,
          children: [
            HomeSection(session: session),
            MarketsSection(session: session),
            PortfolioSection(key: ValueKey('portfolio-$_revision'), session: session, accountId: _portfolioAccount),
            RiskSection(key: ValueKey('risk-$_revision'), session: session, active: _titles[_index] == Strings.risk),
            AccountsSection(key: ValueKey('accounts-$_revision'), session: session, onImport: _importTrades),
          ],
        ),
      ),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _index,
        onDestinationSelected: (index) => setState(() => _index = index),
        destinations: const [
          NavigationDestination(icon: Icon(Icons.home_outlined), selectedIcon: Icon(Icons.home), label: Strings.home),
          NavigationDestination(
            icon: Icon(Icons.candlestick_chart_outlined),
            selectedIcon: Icon(Icons.candlestick_chart),
            label: Strings.markets,
          ),
          NavigationDestination(
            icon: Icon(Icons.pie_chart_outline),
            selectedIcon: Icon(Icons.pie_chart),
            label: Strings.portfolio,
          ),
          NavigationDestination(
            icon: Icon(Icons.shield_outlined),
            selectedIcon: Icon(Icons.shield),
            label: Strings.risk,
          ),
          NavigationDestination(
            icon: Icon(Icons.account_balance_wallet_outlined),
            selectedIcon: Icon(Icons.account_balance_wallet),
            label: Strings.accounts,
          ),
        ],
      ),
    );
  }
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
  const HomeSection({super.key, required this.session});

  final SessionController session;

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
  const AccountsSection({super.key, required this.session, required this.onImport});

  final SessionController session;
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
                child: ListTile(
                  title: Text(account.name),
                  subtitle: Text(
                    [
                      Strings.accountKind(account.kind),
                      account.baseCurrency,
                      Strings.modeName(account.mode),
                      Strings.humanise(account.status.toString()),
                    ].join(' · '),
                  ),
                  trailing: account.simulated ? const SimulatedBadge() : null,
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

class SettingsScreen extends StatelessWidget {
  const SettingsScreen({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.settings),
      actions: [EmergencyStopAction(session: session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: session,
        builder: (_, _) => SettingsSection(session: session),
      ),
    ),
  );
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
              ],
            ),
          ),
        ],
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
