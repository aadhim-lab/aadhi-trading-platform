import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../orders/order_flow.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/account_chooser.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'bot_form.dart';
import 'emergency_stop.dart';
import 'guided_autopilot.dart';
import 'guided_start.dart';
import 'orders.dart';
import 'strategies.dart';

/// The bots of an account. They run on the server; this only shows and steers them.
class BotsSection extends StatelessWidget {
  const BotsSection({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => AccountChooser(
    session: session,
    builder: (context, account) => _AccountBots(session: session, account: account),
    whenNone: (session.me?.canOpenAccounts ?? false)
        ? (load) => FilledButton(
            onPressed: () async {
              await openGuidedStart(context, session);
              await load();
            },
            child: const Text(Strings.startWithTwoQuestions),
          )
        : null,
  );
}

/// The two questions. A bot started there by itself is opened, as after making one by hand.
Future<void> openGuidedStart(BuildContext context, SessionController session) async {
  final navigator = Navigator.of(context);
  final bot = await navigator.push(MaterialPageRoute<api.Bot>(builder: (_) => GuidedStartEntry(session: session)));
  if (bot == null || !navigator.mounted) return;
  await navigator.push(
    MaterialPageRoute<void>(
      builder: (_) => BotScreen(session: session, botId: bot.botId),
    ),
  );
}

class _AccountBots extends StatefulWidget {
  const _AccountBots({required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<_AccountBots> createState() => _AccountBotsState();
}

class _AccountBotsState extends State<_AccountBots> {
  static const _page = 50;

  /// How many of the bots are drawn; all of them are read.
  int _shown = _page;
  late final _bots = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.allBots(widget.account.accountId)),
  );
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _bots.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _bots.load, live: widget.session.live);
    _stopListening = widget.session.live.listen(
      {api.StreamTopic.bots},
      accountId: widget.account.accountId,
      _bots.load,
    );
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _bots.dispose();
    super.dispose();
  }

  Future<void> _open(String botId) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => BotScreen(session: widget.session, botId: botId),
      ),
    );
    if (mounted) await _bots.load();
  }

  Future<void> _new() => _make(BotFormScreen(session: widget.session, account: widget.account));

  Future<void> _guided() => _make(GuidedStartScreen(session: widget.session, account: widget.account));

  Future<void> _make(Widget screen) async {
    final created = await Navigator.of(context).push(MaterialPageRoute<api.Bot>(builder: (_) => screen));
    if (!mounted) return;
    // Without an answer the bot may still have been made, so the list is read again.
    created == null ? await _bots.load() : await _open(created.botId);
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _bots.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.botsIntro),
          if (widget.account.simulated && (widget.session.me?.canTrade ?? false)) ...[
            const SizedBox(height: 16),
            if (widget.session.me?.buildsStrategies ?? false) ...[
              FilledButton(onPressed: _guided, child: const Text(Strings.guidedStart)),
              const Text(Strings.guidedStartIntro),
              const SizedBox(height: 8),
              OutlinedButton(onPressed: _new, child: const Text(Strings.newBot)),
            ] else
              FilledButton(onPressed: _new, child: const Text(Strings.newBot)),
          ],
          LoaderCard<List<api.Bot>>(
            title: Strings.bots,
            simulated: true,
            loader: _bots,
            builder: (context, bots) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (bots.isEmpty) const Text(Strings.noBots, style: TextStyle(fontWeight: FontWeight.w600)),
                for (final bot in bots.take(_shown))
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    onTap: () => _open(bot.botId),
                    title: Text(bot.name),
                    subtitle: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(Strings.strategyKind(bot.kind)),
                        if (bot.stateReason != null) Text(bot.stateReason!),
                        const SizedBox(height: 4),
                        Wrap(
                          spacing: 8,
                          runSpacing: 4,
                          children: [
                            BotStateChip(bot.state),
                            if (bot.standByReason != null)
                              StatusChip(Strings.botWaiting, color: Theme.of(context).colorScheme.outline),
                          ],
                        ),
                      ],
                    ),
                    trailing: const Icon(Icons.chevron_right),
                  ),
                if (bots.length > _shown)
                  TextButton(onPressed: () => setState(() => _shown += _page), child: const Text(Strings.loadMore)),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

class BotStateChip extends StatelessWidget {
  const BotStateChip(this.state, {super.key});

  final api.BotState state;

  @override
  Widget build(BuildContext context) {
    final colors = SemanticColors.of(context);
    return StatusChip(
      Strings.botState(state),
      color: switch (state) {
        api.BotState.RUNNING => colors.positive,
        api.BotState.PAUSED => colors.warning,
        api.BotState.HALTED || api.BotState.ERROR => colors.negative,
        api.BotState.STARTING => Theme.of(context).colorScheme.primary,
        api.BotState.STOPPED => Theme.of(context).colorScheme.outline,
      },
    );
  }
}

enum BotAction {
  start(Strings.startBot, Strings.startBotDetail),
  resume(Strings.resumeBot, Strings.resumeBotDetail),
  pause(Strings.pauseBot, Strings.pauseBotDetail),
  stop(Strings.stopBot, Strings.stopBotDetail);

  const BotAction(this.label, this.detail);

  final String label;
  final String detail;

  /// What makes sense in a state. The server decides again.
  static List<BotAction> forState(api.BotState state) => switch (state) {
    api.BotState.STOPPED => const [start],
    api.BotState.ERROR => const [start, stop],
    api.BotState.PAUSED || api.BotState.HALTED => const [resume, stop],
    api.BotState.RUNNING => const [pause, stop],
    api.BotState.STARTING => const [stop],
  };
}

/// One bot: its state, its controls, its own money and what it did and why.
class BotScreen extends StatefulWidget {
  const BotScreen({super.key, required this.session, required this.botId});

  final SessionController session;
  final String botId;

  @override
  State<BotScreen> createState() => _BotScreenState();
}

class _BotScreenState extends State<BotScreen> {
  late final _bot = Loader(
    widget.session,
    () => widget.session.forAccount(() => widget.session.backend.bot(widget.botId)),
  );
  late final _control = Submission(widget.session);

  /// The version it runs, with the decision on it. A help only: the server decides at the start.
  late final _rules = Loader(
    widget.session,
    () async => widget.session.backend.strategyVersion(_bot.value!.$1.strategyVersionId),
  );
  late final ForegroundTimer _timer;
  late final VoidCallback _stopListening;

  @override
  void initState() {
    super.initState();
    _bot.addListener(_readRules);
    _bot.load();
    _timer = ForegroundTimer(const Duration(seconds: 15), _bot.load, live: widget.session.live);
    _stopListening = widget.session.live.listen({api.StreamTopic.bots}, _bot.load);
  }

  @override
  void dispose() {
    _stopListening();
    _timer.dispose();
    _control.dispose();
    _rules.dispose();
    _bot.dispose();
    super.dispose();
  }

  /// With the bot, until its version is approved: somebody else may approve it meanwhile.
  void _readRules() {
    if (_bot.value == null || _bot.loading || _rules.loading) return;
    if (!(_rules.value?.$1.version.isApproved ?? false)) _rules.load();
  }

  bool get _notApproved => !(_rules.value?.$1.version.isApproved ?? true);

  Future<void> _openStrategy(String strategyId) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => StrategyScreen(session: widget.session, strategyId: strategyId),
      ),
    );
    if (mounted) await Future.wait([_rules.load(), _bot.load()]);
  }

  Future<void> _openAutopilot(api.Bot bot, String guidedStartId) async {
    final navigator = Navigator.of(context);
    final made = await navigator.push(
      MaterialPageRoute<api.Bot>(
        builder: (_) =>
            BotAutopilotScreen(session: widget.session, accountId: bot.accountId, guidedStartId: guidedStartId),
      ),
    );
    // From there a new guided start can be made, which ends on its own bot.
    if (mounted && made != null) {
      await navigator.push(
        MaterialPageRoute<void>(
          builder: (_) => BotScreen(session: widget.session, botId: made.botId),
        ),
      );
    }
    if (mounted) await _bot.load();
  }

  Widget _approval() => ListenableBuilder(
    listenable: _rules,
    builder: (context, _) {
      final rules = _rules.value?.$1;
      if (rules == null || rules.version.isApproved) return const SizedBox.shrink();
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const WarningNote(Strings.versionNotApproved),
          TextButton(onPressed: () => _openStrategy(rules.strategyId), child: const Text(Strings.goToApproval)),
        ],
      );
    },
  );

  Future<void> _act(BotAction action) async {
    await _control.send(action, (key) => widget.session.backend.controlBot(widget.botId, action.name, key: key));
    // Read again in every case: without an answer the action may still have worked.
    if (mounted) await _bot.load();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.bot),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: RefreshIndicator(
        onRefresh: _bot.load,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              LoaderCard<api.Bot>(title: Strings.stateTitle, simulated: true, loader: _bot, builder: _state),
              ListenableBuilder(
                listenable: _bot,
                builder: (context, _) {
                  final bot = _bot.value?.$1;
                  if (bot == null) return const SizedBox.shrink();
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      _Part(title: Strings.botMoney, simulated: true, children: _money(bot)),
                      _Part(title: Strings.botActivity, simulated: true, children: _activity(context, bot)),
                      _Part(title: Strings.howItRuns, children: _setup(bot)),
                    ],
                  );
                },
              ),
            ],
          ),
        ),
      ),
    ),
  );

  Widget _state(BuildContext context, api.Bot bot) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Text(bot.name, style: Theme.of(context).textTheme.titleLarge),
      const SizedBox(height: 8),
      Wrap(
        spacing: 8,
        runSpacing: 4,
        children: [
          BotStateChip(bot.state),
          StatusChip(Strings.strategyKind(bot.kind), color: Theme.of(context).colorScheme.outline),
        ],
      ),
      if (bot.stateReason != null) ...[const SizedBox(height: 8), Text(bot.stateReason!)],
      if (bot.standByReason != null) ...[
        const SizedBox(height: 8),
        Text(Strings.botWaitingFor(bot.standByReason!), style: const TextStyle(fontWeight: FontWeight.w600)),
      ],
      if (bot.guidedStartId case final guidedStartId?)
        Align(
          alignment: AlignmentDirectional.centerStart,
          child: TextButton(
            onPressed: () => _openAutopilot(bot, guidedStartId),
            child: const Text(Strings.botAutopilot),
          ),
        ),
      _approval(),
      if (bot.nextRunAt != null) ValueRow(Strings.nextLook, Strings.moment(bot.nextRunAt!)),
      if (bot.lastDecisionAt != null) ValueRow(Strings.lastDecision, Strings.moment(bot.lastDecisionAt!)),
      if (widget.session.me?.canTrade ?? false)
        ListenableBuilder(
          listenable: Listenable.merge([_control, _rules]),
          builder: (context, _) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (_control.failure != null) FailureView(failure: _control.failure!, compact: true),
              for (final action in BotAction.forState(bot.state)) ...[
                const SizedBox(height: 12),
                action == BotAction.stop
                    ? OutlinedButton(onPressed: _control.busy ? null : () => _act(action), child: Text(action.label))
                    : FilledButton(
                        onPressed: _control.busy || (_notApproved && action != BotAction.pause)
                            ? null
                            : () => _act(action),
                        child: Text(action.label),
                      ),
                const SizedBox(height: 4),
                Text(action.detail, style: Theme.of(context).textTheme.bodySmall),
              ],
              if (_control.busy) const LinearProgressIndicator(minHeight: 2),
            ],
          ),
        ),
    ],
  );

  List<Widget> _money(api.Bot bot) => [
    SharingNotice(bot.sharingNotice),
    ValueRow(Strings.capital, Strings.money(bot.capital)),
    ValueRow(Strings.cash, Strings.money(bot.cash)),
    ValueRow(Strings.realisedPnl, Strings.signedMoney(bot.realizedPnl).$1),
    ValueRow(Strings.costsPaid, Strings.money(bot.feesPaid)),
    ValueRow(Strings.waitingOrders, '${bot.openOrders ?? Strings.unknownAmount}'),
    for (final holding in bot.holdings)
      InstrumentBuilder(
        backend: widget.session.backend,
        id: holding.instrumentId,
        builder: (context, instrument) => ValueRow(
          Strings.holds(instrument?.symbol ?? holding.instrumentId),
          Strings.holdingAt(holding.quantity, holding.averageCost),
        ),
      ),
    const SizedBox(height: 8),
    const Text(Strings.botMoneyDetail),
  ];

  List<Widget> _activity(BuildContext context, api.Bot bot) => [
    if (bot.recentActivity.isEmpty) const Text(Strings.noBotActivity),
    for (final pass in bot.recentActivity)
      Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '${Strings.moment(pass.at)} · ${Strings.botOutcome(pass.outcome)}',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            // The words carry the alert, not the icon's colour alone.
            pass.alert ? WarningNote(Strings.needsAttention(pass.summary)) : Text(pass.summary),
            for (final orderId in pass.orderIds)
              Align(
                alignment: AlignmentDirectional.centerStart,
                child: TextButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => OrderScreen(session: widget.session, orderId: orderId),
                    ),
                  ),
                  child: const Text(Strings.seeTheOrder),
                ),
              ),
          ],
        ),
      ),
  ];

  List<Widget> _setup(api.Bot bot) => [
    for (final id in bot.instrumentIds)
      InstrumentBuilder(
        backend: widget.session.backend,
        id: id,
        builder: (context, instrument) => ValueRow(Strings.instrument, instrument?.symbol ?? id),
      ),
    ValueRow(Strings.whenItLooks, Strings.botSchedule(bot.schedule)),
    ValueRow(Strings.madeAt, Strings.moment(bot.createdAt)),
    const SizedBox(height: 8),
    const Text(Strings.botRunsOnServer),
  ];
}

class _Part extends StatelessWidget {
  const _Part({required this.title, required this.children, this.simulated = false});

  final String title;
  final List<Widget> children;
  final bool simulated;

  @override
  Widget build(BuildContext context) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(child: Text(title, style: Theme.of(context).textTheme.titleMedium)),
              if (simulated) const SimulatedBadge(),
            ],
          ),
          const SizedBox(height: 8),
          ...children,
        ],
      ),
    ),
  );
}
