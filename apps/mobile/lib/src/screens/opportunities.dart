import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/account_chooser.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'decision.dart';
import 'emergency_stop.dart';
import 'fx_rates.dart';

/// Every trade a strategy put forward and what the checks decided, declined ones included.
class OpportunitiesSection extends StatelessWidget {
  const OpportunitiesSection({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => AccountChooser(
    session: session,
    builder: (context, account) => _OpportunityList(session: session, account: account),
  );
}

String _estimate(api.Money? money) => money == null ? Strings.notWorkedOut : Strings.money(money);

String _instrumentName(api.Instrument? instrument, String id) => instrument?.symbol ?? id;

class _OpportunityList extends StatefulWidget {
  const _OpportunityList({required this.session, required this.account});

  final SessionController session;
  final api.Account account;

  @override
  State<_OpportunityList> createState() => _OpportunityListState();
}

class _OpportunityListState extends State<_OpportunityList> {
  static const _page = 50;

  /// The outcomes an evaluated idea can have. A proposal is not an approval: risk decides later.
  static const _outcomes = [
    api.DecisionCode.PROPOSED,
    api.DecisionCode.NO_TRADE,
    api.DecisionCode.REJECTED,
    api.DecisionCode.EXPIRED,
  ];

  api.DecisionCode? _decision;
  int _limit = _page;
  late final _items = Loader(
    widget.session,
    () => widget.session.forAccount(
      () => widget.session.backend.opportunities(widget.account.accountId, decision: _decision, limit: _limit),
    ),
  );

  @override
  void initState() {
    super.initState();
    _items.load();
  }

  @override
  void dispose() {
    _items.dispose();
    super.dispose();
  }

  void _show(api.DecisionCode? decision, {int limit = _page}) {
    setState(() {
      _decision = decision;
      _limit = limit;
    });
    _items.load();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _items.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.opportunitiesIntro),
          LoaderCard<api.OpportunityPage>(
            title: Strings.opportunities,
            simulated: true,
            loader: _items,
            builder: (context, page) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                DropdownButtonFormField<api.DecisionCode?>(
                  initialValue: _decision,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: Strings.decisionLabel,
                    border: OutlineInputBorder(),
                    isDense: true,
                  ),
                  items: [
                    const DropdownMenuItem(child: Text(Strings.allDecisions)),
                    for (final code in _outcomes)
                      DropdownMenuItem(value: code, child: Text(Strings.decisionCode(code))),
                  ],
                  onChanged: _show,
                ),
                const SizedBox(height: 8),
                if (page.items.isEmpty) ...[
                  Text(
                    _decision == null ? Strings.noOpportunities : Strings.noOpportunitiesHere,
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                  if (_decision == null) const Text(Strings.noOpportunitiesDetail),
                ],
                for (final notice in {for (final i in page.items) ?i.sharingNotice}) SharingNotice(notice),
                for (final item in page.items) _tile(context, item),
                if (page.nextCursor != null && _limit < 500)
                  TextButton(
                    onPressed: _items.loading ? null : () => _show(_decision, limit: _limit + _page),
                    child: const Text(Strings.loadMore),
                  ),
                if (page.items.isNotEmpty) Text(Strings.estimatesNote, style: Theme.of(context).textTheme.bodySmall),
              ],
            ),
          ),
        ],
      ),
    ),
  );

  Widget _tile(BuildContext context, api.OpportunityCandidate item) => ListTile(
    contentPadding: EdgeInsets.zero,
    onTap: () => Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => OpportunityScreen(session: widget.session, candidateId: item.candidateId),
      ),
    ),
    title: _Instruments(
      session: widget.session,
      ids: item.instrumentIds,
      builder: (names) => Text([if (item.side != null) Strings.side(item.side!), names].join(' ')),
    ),
    subtitle: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          item.decisionCode == api.DecisionCode.PROPOSED ? Strings.sentToRisk : Strings.reasonCode(item.decisionReason),
        ),
        Text('${Strings.cautiousAfterCosts}: ${_estimate(item.conservativeNetEdge)}'),
        Text(Strings.moment(item.observationTime)),
        const SizedBox(height: 4),
        StatusChip(Strings.decisionCode(item.decisionCode), color: Theme.of(context).colorScheme.outline),
      ],
    ),
    trailing: const Icon(Icons.chevron_right),
  );
}

/// The names of the instruments in one candidate, usually one.
class _Instruments extends StatelessWidget {
  const _Instruments({required this.session, required this.ids, required this.builder, this.before = const []});

  final SessionController session;
  final List<String> ids;
  final Widget Function(String names) builder;
  final List<String> before;

  @override
  Widget build(BuildContext context) => before.length == ids.length
      ? builder(before.join(', '))
      : InstrumentBuilder(
          key: ValueKey(ids[before.length]),
          backend: session.backend,
          id: ids[before.length],
          builder: (context, instrument) => _Instruments(
            session: session,
            ids: ids,
            builder: builder,
            before: [...before, _instrumentName(instrument, ids[before.length])],
          ),
        );
}

/// Everything behind one evaluated idea. It never changes once recorded.
class OpportunityScreen extends StatefulWidget {
  const OpportunityScreen({super.key, required this.session, required this.candidateId});

  final SessionController session;
  final String candidateId;

  @override
  State<OpportunityScreen> createState() => _OpportunityScreenState();
}

class _OpportunityScreenState extends State<OpportunityScreen> {
  /// A rate was entered from this page. The idea itself never changes.
  api.FxRate? _rateSaved;
  late final _evidence = Loader(widget.session, () => widget.session.backend.opportunity(widget.candidateId));

  @override
  void initState() {
    super.initState();
    _evidence.load();
  }

  @override
  void dispose() {
    _evidence.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.opportunity),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: _evidence,
        builder: (context, _) {
          final evidence = _evidence.value?.$1;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_evidence.failure != null) FailureView(failure: _evidence.failure!, onRetry: _evidence.load),
                if (evidence != null)
                  ..._detail(context, evidence)
                else if (_evidence.loading)
                  const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );

  Future<void> _enterRate(String accountId, String from, String to) async {
    final made = await FxRateFormScreen.open(
      context,
      session: widget.session,
      accountId: accountId,
      currencies: [from],
      base: to,
    );
    if (mounted && made != null) setState(() => _rateSaved = made);
  }

  List<Widget> _detail(BuildContext context, api.DecisionEvidence evidence) {
    final theme = Theme.of(context);
    final c = evidence.candidate;
    final code = Strings.decisionCode(c.decisionCode);
    final check = evidence.attestation;
    final range = c.forecastRange;
    final costs = c.costBreakdown;
    final breaches = c.sizeBreaches ?? const [];
    final coverage = c.costCoverage ?? const [];
    final score = c.opportunityScore;
    final fx = c.fxQuote;
    final (from, to) = (c.currency, c.settlementCurrency);
    final saved = _rateSaved;
    final savedOld = saved != null && FxRateFormScreen.tooOldForIdeas(saved);
    final noRate = fx == null && c.absences.any((a) => a.field == 'fx_quote');
    Widget title(String text) => Padding(
      padding: const EdgeInsets.only(top: 24, bottom: 8),
      child: Text(text, style: theme.textTheme.titleMedium),
    );
    return [
      _Instruments(
        session: widget.session,
        ids: c.instrumentIds,
        builder: (names) => Text(names, style: theme.textTheme.titleLarge),
      ),
      const SizedBox(height: 8),
      Wrap(
        spacing: 8,
        runSpacing: 4,
        children: [
          StatusChip(code, color: theme.colorScheme.outline),
          if (evidence.simulated) const SimulatedBadge(),
        ],
      ),
      SharingNotice(evidence.sharingNotice ?? c.sharingNotice),
      title(Strings.whatWasDecided),
      Text(c.decisionCode == api.DecisionCode.PROPOSED ? evidence.plainReason : '$code.'),
      for (final reason in c.reasonCodes)
        if (reason != api.ReasonCode.OK) Text(Strings.reasonCode(reason)),
      if (c.absences.isNotEmpty)
        WarningNote(
          [
            Strings.missingThen,
            for (final a in c.absences) '${Strings.ideaField(a.field)}: ${Strings.absence(a.reason)}',
          ].join('\n'),
        ),
      if (from != null && to != null && from != to && (noRate || (fx?.stale ?? false))) ...[
        WarningNote(
          '${noRate ? Strings.ideaNeedsRate(from, to) : Strings.ideaRateOld(from, to)} ${Strings.ideaRateHelp}',
        ),
        if (saved != null) Text(savedOld ? Strings.rateSavedOld : Strings.rateSaved),
        if (saved == null || savedOld)
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: OutlinedButton(
              onPressed: () => _enterRate(c.accountScope, from, to),
              child: const Text(Strings.enterRate),
            ),
          ),
      ],
      if (breaches.isNotEmpty)
        WarningNote([Strings.sizeNotPlaceable, for (final b in breaches) Strings.sizeBreach(b)].join('\n')),
      Align(
        alignment: AlignmentDirectional.centerStart,
        child: TextButton(
          onPressed: () => Navigator.of(context).push(
            MaterialPageRoute<void>(
              builder: (_) => DecisionScreen(session: widget.session, decisionId: c.decisionId),
            ),
          ),
          child: const Text(Strings.openDecision),
        ),
      ),
      title(Strings.estimateBefore),
      ValueRow(Strings.beforeCosts, _estimate(c.grossEdge)),
      if (costs == null) const ValueRow(Strings.allCosts, Strings.notWorkedOut) else ChargesView(costs, zeros: true),
      ValueRow(Strings.afterCosts, _estimate(c.netEdge)),
      ValueRow(Strings.afterUncertainty, _estimate(c.conservativeNetEdge)),
      ValueRow(Strings.leastAccepted, _estimate(c.threshold)),
      Text([Strings.estimatesNote, ?evidence.costBasis].join(' '), style: theme.textTheme.bodySmall),
      if (fx != null && fx.basis == api.FxQuoteBasisEnum.RECORDED_RATE && from != null && to != null) ...[
        const SizedBox(height: 8),
        const Text(Strings.currencyConversion),
        FxRateView(from: from, to: to, rate: fx.bid, asOf: fx.asOf, origin: fx.origin, stale: fx.stale ?? false),
      ],
      if (coverage.isNotEmpty)
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          title: const Text(Strings.dependingCosts),
          children: [
            for (final cost in coverage)
              ValueRow(
                Strings.costComponent(cost.component),
                cost.applies ? Strings.amount(cost.amount, costs?.currency) : Strings.doesNotApply(cost.reason),
              ),
          ],
        ),
      if (score != null) ...[
        title(Strings.comparedWithOthers),
        for (final s in score.scenarios)
          ValueRow(Strings.scenario(s.name, Strings.amount(s.price)), Strings.signedMoney(s.netEdge).$1),
        ValueRow(Strings.score, Strings.signedFraction(score.score)),
        ValueRow(Strings.confidence, Strings.amount(score.confidence)),
        ValueRow(Strings.liquidityHeadroom, Strings.amount(score.liquidityHeadroom)),
        Text(score.statement, style: theme.textTheme.bodySmall),
      ],
      title(Strings.basedOn),
      ValueRow(Strings.sideLabel, c.side == null ? Strings.notGiven : Strings.side(c.side!)),
      ValueRow(Strings.quantityLabel, c.quantity == null ? Strings.notGiven : Strings.amount(c.quantity)),
      ValueRow(
        Strings.middlePrice,
        c.referencePrice == null ? Strings.unknownAmount : Strings.amount(c.referencePrice),
      ),
      if (range != null)
        ValueRow(
          Strings.forecastPrice,
          Strings.forecastRange(Strings.amount(range.expected), Strings.amount(range.low), Strings.amount(range.high)),
        ),
      ValueRow(Strings.confidence, c.confidence == null ? Strings.notGiven : Strings.amount(c.confidence)),
      ValueRow(Strings.seenAt, Strings.moment(c.observationTime)),
      ValueRow(Strings.validUntil, Strings.moment(c.expiryTime)),
      ValueRow(Strings.strategyVersion, c.strategyVersion),
      if (evidence.emptyFields.isNotEmpty)
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          title: const Text(Strings.emptyFields),
          expandedCrossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (final a in evidence.emptyFields) Text('${Strings.ideaField(a.field)}: ${Strings.absence(a.reason)}'),
          ],
        ),
      title(Strings.secondCheck),
      if (check == null)
        const Text(Strings.noSecondCheck)
      else ...[
        Text(
          check.result == api.ValidationAttestationResultEnum.ATTESTED
              ? Strings.secondCheckAgreed
              : Strings.secondCheckDisagreed,
        ),
        Text(Strings.secondCheckAt(Strings.moment(check.attestedAt)), style: theme.textTheme.bodySmall),
      ],
    ];
  }
}
