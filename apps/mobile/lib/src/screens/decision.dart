import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';

/// Why one order or proposal was accepted or refused, from the signed events and nothing else.
class DecisionScreen extends StatefulWidget {
  const DecisionScreen({super.key, required this.session, required this.decisionId});

  final SessionController session;
  final String decisionId;

  @override
  State<DecisionScreen> createState() => _DecisionScreenState();
}

class _DecisionScreenState extends State<DecisionScreen> {
  late final _decision = Loader(widget.session, () => widget.session.backend.decision(widget.decisionId));
  late final _timeline = Loader(widget.session, () => widget.session.backend.decisionTimeline(widget.decisionId));

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  @override
  void dispose() {
    _decision.dispose();
    _timeline.dispose();
    super.dispose();
  }

  Future<void> _refresh() => Future.wait([_decision.load(), _timeline.load()]);

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.decision),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: RefreshIndicator(
        onRefresh: _refresh,
        child: SingleChildScrollView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              ListenableBuilder(
                listenable: _decision,
                builder: (context, _) {
                  final decision = _decision.value?.$1;
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (_decision.failure != null)
                        FailureView(failure: _decision.failure!, onRetry: _decision.load, compact: decision != null),
                      if (decision != null)
                        ..._about(context, decision)
                      else if (_decision.loading)
                        const LinearProgressIndicator(minHeight: 2),
                    ],
                  );
                },
              ),
              LoaderCard<api.DecisionTimeline>(
                title: Strings.whatHappened,
                loader: _timeline,
                builder: (context, timeline) => Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    for (final event in timeline.events) _EventView(event),
                    if (!timeline.complete) const Text(Strings.moreMayFollow),
                  ],
                ),
              ),
              Text(Strings.signedNote, style: Theme.of(context).textTheme.bodySmall),
            ],
          ),
        ),
      ),
    ),
  );

  List<Widget> _about(BuildContext context, api.DecisionPassport decision) {
    final theme = Theme.of(context);
    final reasons = decision.reasonCodes.map(Strings.reasonCode).join(', ');
    final strategy = decision.strategyVersion;
    return [
      Wrap(
        spacing: 8,
        runSpacing: 4,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          StatusChip(Strings.decisionCode(decision.decisionCode), color: theme.colorScheme.outline),
          if (decision.simulated) const SimulatedBadge(),
        ],
      ),
      const SizedBox(height: 16),
      Text(Strings.why, style: theme.textTheme.titleMedium),
      Text(decision.plainReason ?? (reasons.isEmpty ? Strings.reasonNotReadable : reasons)),
      const Divider(height: 32),
      Text(Strings.aboutDecision, style: theme.textTheme.titleMedium),
      InstrumentBuilder(
        backend: widget.session.backend,
        id: decision.instrumentId,
        builder: (context, instrument) => ValueRow(
          Strings.instrument,
          instrument == null ? decision.instrumentId : '${instrument.symbol} · ${instrument.venue}',
        ),
      ),
      ValueRow(Strings.decided, Strings.moment(decision.decisionTimeUtc)),
      ValueRow(
        Strings.proposedBy,
        strategy == null
            ? Strings.notRecorded
            : (strategy.startsWith('manual-order@') ? Strings.aPersonByHand : strategy),
      ),
      if (decision.modelVersion != null) ValueRow(Strings.model, decision.modelVersion!),
      const SizedBox(height: 8),
      SelectableText('${Strings.reference}: ${decision.decisionId}', style: theme.textTheme.bodySmall),
      const SizedBox(height: 16),
    ];
  }
}

class _EventView extends StatelessWidget {
  const _EventView(this.event);

  final api.PassportEvent event;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final hash = event.eventHash;
    return Container(
      margin: const EdgeInsets.symmetric(vertical: 8),
      padding: const EdgeInsets.only(left: 12),
      decoration: BoxDecoration(
        border: Border(left: BorderSide(width: 2, color: theme.colorScheme.outlineVariant)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(Strings.recordEvent(event.eventType), style: const TextStyle(fontWeight: FontWeight.w600)),
          Text(Strings.moment(event.eventTime), style: theme.textTheme.bodySmall),
          for (final fact in eventFacts(event)) Text(fact),
          Text(
            Strings.signedAs('${hash.substring(0, 8)}…${hash.substring(hash.length - 6)}'),
            style: theme.textTheme.bodySmall,
          ),
        ],
      ),
    );
  }
}

/// What an event says, read from its signed payload. Anything not understood is left out,
/// never guessed.
List<String> eventFacts(api.PassportEvent event) {
  final payload = event.payload;
  String? text(String key) => switch (payload[key]) {
    final String value when value.isNotEmpty => value,
    _ => null,
  };
  String withReasons(String said) {
    final codes = payload['reason_codes'];
    final why = [
      if (codes is List)
        for (final code in codes.whereType<String>())
          if (code != 'OK') Strings.reasonCodeText(code),
    ].join(', ');
    return why.isEmpty ? said : '$said: $why';
  }

  switch (event.eventType) {
    case api.PassportEventType.CANDIDATE_ADMITTED:
      final side = text('side');
      final quantity = text('quantity');
      if (side == null || quantity == null || !TypedNumber.isPositive(quantity)) return const [];
      final known = api.Side.fromJson(side);
      return ['${known == null ? Strings.humanise(side) : Strings.side(known)} ${Strings.amount(quantity)}'];
    case api.PassportEventType.RISK_DECIDED:
      final listed = payload['checks'];
      final checks = [
        if (listed is List)
          for (final check in listed)
            if (check is Map && check['passed'] is bool) check,
      ];
      final failed = [
        for (final check in checks)
          if (check['passed'] == false) check,
      ];
      return [
        switch (text('outcome')) {
          'APPROVED' => Strings.accepted,
          'REJECTED' => Strings.refused,
          final other? => Strings.humanise(other),
          null => Strings.notRecorded,
        },
        Strings.checksOf(checks.length - failed.length, checks.length),
        for (final check in failed) ...[
          if (check['check'] case final String name) Strings.riskCheck(name),
          if (check['limit'] case final String limit)
            Strings.checkAgainstLimit(limit, check['observed'] as String? ?? Strings.notKnown),
        ],
      ];
    case api.PassportEventType.DECISION_MADE:
      final code = text('decision_code');
      if (code == null) return const [];
      final known = api.DecisionCode.fromJson(code);
      return [withReasons(known == null ? Strings.humanise(code) : Strings.decisionCode(known))];
    case api.PassportEventType.ORDER_STATE:
      final state = text('state');
      if (state == null) return const [];
      final known = api.OrderState.fromJson(state);
      return [known == null ? Strings.humanise(state) : Strings.orderState(known)];
    case api.PassportEventType.ELIGIBILITY_CHECKED:
      final status = text('eligibility_status');
      return status == null ? const [] : [withReasons(Strings.humanise(status))];
    case api.PassportEventType.RECONCILED:
      return [text('status') == 'RECONCILED' ? Strings.booksAgree : Strings.booksDiffer];
    case api.PassportEventType.CORRECTION:
      return [?text('reason')];
    case api.PassportEventType.VALIDATION_ATTESTED || api.PassportEventType.PROPOSED || api.PassportEventType.FILL:
      return const [];
  }
}
