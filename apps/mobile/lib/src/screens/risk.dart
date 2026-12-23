import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../risk/authority.dart';
import '../risk/limit_fields.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'emergency_stop.dart';
import 'risk_forms.dart';

/// Emergency stops, an account's limits, what bots may do, and the latest risk decisions.
class RiskSection extends StatefulWidget {
  const RiskSection({super.key, required this.session, required this.active});

  final SessionController session;

  /// True while this is the section on screen. It is read again each time it is opened and
  /// each time the app comes back, because someone else may have stopped or resumed trading.
  final bool active;

  @override
  State<RiskSection> createState() => _RiskSectionState();
}

class _RiskSectionState extends State<RiskSection> {
  late final _halts = Loader(widget.session, widget.session.backend.allHalts);
  late final _accounts = Loader(widget.session, () async {
    final all = await widget.session.backend.allAccounts();
    return [
      for (final a in all)
        if (a.kind == api.AccountKind.PAPER) a,
    ];
  });
  late final _lifecycle = AppLifecycleListener(
    onResume: () {
      if (widget.active) _refresh();
    },
  );
  final _account = GlobalKey<_AccountRiskState>();
  String? _accountId;

  @override
  void initState() {
    super.initState();
    _lifecycle; // starts listening
    widget.session.backend.haltAttempts.addListener(_halts.load);
    if (widget.active) _refresh();
  }

  @override
  void didUpdateWidget(RiskSection oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.active && !oldWidget.active) _refresh();
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    widget.session.backend.haltAttempts.removeListener(_halts.load);
    _halts.dispose();
    _accounts.dispose();
    super.dispose();
  }

  Future<void> _refresh() => Future.wait([_halts.load(), _accounts.load(), ?_account.currentState?.refresh()]);

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _accounts,
    builder: (context, _) {
      final accounts = _accounts.value?.$1 ?? const <api.Account>[];
      final account = accounts.where((a) => a.accountId == _accountId).firstOrNull ?? accounts.firstOrNull;
      return RefreshIndicator(
        onRefresh: _refresh,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Text(Strings.riskIntro),
              const SizedBox(height: 16),
              LoaderCard<List<api.Halt>>(
                title: Strings.emergencyStops,
                loader: _halts,
                builder: (context, halts) => halts.isEmpty
                    ? const _Empty(Strings.neverStopped, Strings.neverStoppedDetail)
                    : Column(
                        children: [
                          for (final halt in halts) _HaltTile(session: widget.session, halt: halt, accounts: accounts),
                        ],
                      ),
              ),
              if (_accounts.failure != null)
                FailureView(failure: _accounts.failure!, onRetry: _accounts.load, compact: true),
              if (accounts.length > 1)
                Padding(
                  padding: const EdgeInsets.only(top: 16),
                  child: DropdownButtonFormField<String>(
                    key: ValueKey(accounts.length),
                    initialValue: account!.accountId,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: Strings.account,
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                    items: [for (final a in accounts) DropdownMenuItem(value: a.accountId, child: Text(a.name))],
                    onChanged: (id) => setState(() => _accountId = id),
                  ),
                ),
              if (account != null)
                // A new account gets a new set of cards: one account's limits never show
                // under another's name.
                KeyedSubtree(
                  key: ValueKey(account.accountId),
                  child: _AccountRisk(key: _account, session: widget.session, account: account),
                ),
            ],
          ),
        ),
      );
    },
  );
}

/// One part of a screen with its own answer: loading, failed, or shown with the time it was read.
class LoaderCard<T> extends StatelessWidget {
  const LoaderCard({
    super.key,
    required this.title,
    required this.loader,
    required this.builder,
    this.simulated = false,
  });

  final String title;
  final Loader<T> loader;
  final Widget Function(BuildContext context, T value) builder;
  final bool simulated;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ListenableBuilder(
      listenable: loader,
      builder: (context, _) {
        final value = loader.value;
        final failure = loader.failure;
        return Card(
          margin: const EdgeInsets.only(top: 16),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(child: Text(title, style: theme.textTheme.titleMedium)),
                    if (simulated) const SimulatedBadge(),
                  ],
                ),
                const SizedBox(height: 8),
                if (failure != null) FailureView(failure: failure, onRetry: loader.load, compact: true),
                if (value != null)
                  builder(context, value.$1)
                else if (loader.loading)
                  const LinearProgressIndicator(minHeight: 2),
                if (loader.readAt != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 8),
                    child: Text(
                      '${Strings.asOf} ${Strings.moment(loader.readAt!)}',
                      style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                    ),
                  ),
              ],
            ),
          ),
        );
      },
    );
  }
}

class _Empty extends StatelessWidget {
  const _Empty(this.title, [this.detail]);

  final String title;
  final String? detail;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
      if (detail != null) Text(detail!),
    ],
  );
}

class _HaltTile extends StatelessWidget {
  const _HaltTile({required this.session, required this.halt, required this.accounts});

  final SessionController session;
  final api.Halt halt;
  final List<api.Account> accounts;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    final theme = Theme.of(context);
    final active = halt.status == api.HaltStatusEnum.ACTIVE;
    final name = accounts.where((a) => a.accountId == halt.scopeId).firstOrNull?.name ?? halt.scopeId;
    final note = theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                [Strings.haltScope(halt.scope), ?name].join(': '),
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
              StatusChip(
                active ? Strings.statusStopped : Strings.statusResumed,
                color: active ? colors.negative : theme.colorScheme.outline,
              ),
              if (active && halt.unresolvedExposure) StatusChip(Strings.ordersStillOpen, color: colors.warning),
            ],
          ),
          Text(halt.reason),
          Text('${Strings.statusStopped} ${Strings.moment(halt.createdAt)}', style: note),
          if (halt.resumedAt != null) Text('${Strings.statusResumed} ${Strings.moment(halt.resumedAt!)}', style: note),
          ValueRow(Strings.openOrdersWhenStopped, '${halt.openOrdersAtHalt}'),
          ValueRow(Strings.cancelRequestsSent, '${halt.cancelRequestsSent}'),
          if (active)
            if (session.me?.canResume(halt) ?? false)
              Align(
                alignment: AlignmentDirectional.centerStart,
                child: OutlinedButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => ResumeScreen(session: session, halt: halt),
                    ),
                  ),
                  child: const Text(Strings.resume),
                ),
              )
            else
              Text(
                halt.scope == api.HaltScope.PLATFORM ? Strings.supportMustResume : Strings.officerMustResume,
                style: note,
              ),
        ],
      ),
    );
  }
}

class _AccountRisk extends StatefulWidget {
  const _AccountRisk({super.key, required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<_AccountRisk> createState() => _AccountRiskState();
}

class _AccountRiskState extends State<_AccountRisk> {
  // The account is refused until the token lists it, so each read may renew the token once.
  Loader<T> _loader<T>(Future<T> Function(String accountId) read) =>
      Loader(widget.session, () => widget.session.forAccount(() => read(widget.account.accountId)));

  late final _policy = _loader(widget.session.backend.riskPolicy);
  late final _mandates = _loader(widget.session.backend.mandates);
  late final _decisions = _loader(widget.session.backend.riskDecisions);

  @override
  void initState() {
    super.initState();
    refresh();
  }

  @override
  void dispose() {
    _policy.dispose();
    _mandates.dispose();
    _decisions.dispose();
    super.dispose();
  }

  Future<void> refresh() => Future.wait([_policy.load(), _mandates.load(), _decisions.load()]);

  Future<void> _open(Widget screen, Loader<Object?> changed) async {
    await Navigator.of(context).push(MaterialPageRoute<bool>(builder: (_) => screen));
    // Read again even when nothing was sent: a refusal often means someone else changed it.
    if (mounted) await changed.load();
  }

  @override
  Widget build(BuildContext context) {
    final account = widget.account;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        LoaderCard<api.RiskPolicy?>(title: Strings.limitsFor(account.name), loader: _policy, builder: _limits),
        LoaderCard<List<api.Mandate>>(
          title: Strings.botPermissionsFor(account.name),
          loader: _mandates,
          builder: (context, mandates) => mandates.isEmpty
              ? const _Empty(Strings.noBot, Strings.noBotDetail)
              : Column(children: [for (final m in mandates) _mandate(context, m)]),
        ),
        LoaderCard<List<api.RiskDecision>>(
          title: Strings.decisionsFor(account.name),
          simulated: account.simulated,
          loader: _decisions,
          builder: (context, decisions) => decisions.isEmpty
              ? const _Empty(Strings.noDecisions)
              : Column(children: [for (final d in decisions) _decision(context, d)]),
        ),
      ],
    );
  }

  Widget _limits(BuildContext context, api.RiskPolicy? policy) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      if (policy == null)
        const WarningNote('${Strings.noLimits} ${Strings.noLimitsDetail}')
      else ...[
        for (final field in LimitField.values) ValueRow(field.label, field.shown(policy.limits)),
        const SizedBox(height: 4),
        Text(Strings.policyVersion(policy.version, policy.effectiveFrom), style: Theme.of(context).textTheme.bodySmall),
      ],
      if (widget.session.me?.canSetLimits ?? false)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: OutlinedButton(
            onPressed: () =>
                _open(LimitsScreen(session: widget.session, account: widget.account, policy: policy), _policy),
            child: Text(policy == null ? Strings.setLimits : Strings.changeLimits),
          ),
        ),
    ],
  );

  Widget _mandate(BuildContext context, api.Mandate mandate) {
    final colors = SemanticColors.of(context);
    final proposed = mandate.status == api.MandateStatusEnum.PROPOSED;
    final approved = mandate.status == api.MandateStatusEnum.APPROVED;
    void decide({required bool approve}) =>
        _open(MandateScreen(session: widget.session, mandate: mandate, approve: approve), _mandates);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: StatusChip(
              Strings.mandateStatus(mandate.status),
              color: proposed ? colors.warning : (approved ? colors.positive : Theme.of(context).colorScheme.outline),
            ),
          ),
          ValueRow(Strings.capital, Strings.money(mandate.terms.maxCapital)),
          ValueRow(Strings.largestLoss, Strings.money(mandate.terms.maxLoss)),
          ValueRow(Strings.until, Strings.moment(mandate.terms.expiresAt)),
          if (proposed || approved)
            Wrap(
              spacing: 8,
              children: [
                if (proposed && (widget.session.me?.canApprove(mandate) ?? false))
                  OutlinedButton(onPressed: () => decide(approve: true), child: const Text(Strings.review)),
                TextButton(onPressed: () => decide(approve: false), child: const Text(Strings.withdraw)),
              ],
            ),
        ],
      ),
    );
  }

  Widget _decision(BuildContext context, api.RiskDecision decision) {
    final colors = SemanticColors.of(context);
    final approved = decision.outcome == api.RiskOutcome.APPROVED;
    final failed = decision.checks.where((c) => !c.passed).map((c) => Strings.riskCheck(c.check)).join(', ');
    final reasons = decision.reasonCodes.map(Strings.reasonCode).join(', ');
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: StatusChip(
              approved ? Strings.approved : Strings.rejected,
              color: approved ? colors.positive : colors.negative,
            ),
          ),
          // The parser leaves out a code it does not know. A refusal never shows without a word on why.
          if (reasons.isNotEmpty) Text(reasons) else if (!approved) const Text(Strings.reasonNotReadable),
          if (failed.isNotEmpty) Text('${Strings.checksFailed}: $failed'),
          Text(Strings.moment(decision.decidedAt), style: Theme.of(context).textTheme.bodySmall),
        ],
      ),
    );
  }
}
