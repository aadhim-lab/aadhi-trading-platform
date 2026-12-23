import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../risk/authority.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/account_chooser.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'decision.dart';
import 'order_ticket.dart';
import 'orders.dart';

/// Questions about an account or an instrument, answered as statements with their records.
///
/// The assistant can place nothing and change nothing. The screen shows what the server let
/// through, says which statements have no record behind them, and says what was withheld.
class AssistantSection extends StatefulWidget {
  const AssistantSection({super.key, required this.session});

  final SessionController session;

  @override
  State<AssistantSection> createState() => _AssistantSectionState();
}

class _AssistantSectionState extends State<AssistantSection> {
  late final _agents = Loader(widget.session, widget.session.backend.assistantAgents);
  late final _usage = Loader(widget.session, widget.session.backend.assistantUsage);
  bool _aboutInstrument = false;

  @override
  void initState() {
    super.initState();
    _agents.load();
    if (widget.session.me?.readsAudit ?? false) _usage.load();
  }

  @override
  void dispose() {
    _agents.dispose();
    _usage.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _agents,
    builder: (context, _) {
      final list = _agents.value?.$1;
      if (list == null) {
        return Center(
          child: _agents.failure == null
              ? const CircularProgressIndicator()
              : FailureView(failure: _agents.failure!, onRetry: _agents.load),
        );
      }
      return Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
            child: SegmentedButton<bool>(
              segments: const [
                ButtonSegment(value: false, label: Text(Strings.assistantAccount)),
                ButtonSegment(value: true, label: Text(Strings.assistantInstrument)),
              ],
              selected: {_aboutInstrument},
              onSelectionChanged: (chosen) => setState(() => _aboutInstrument = chosen.single),
            ),
          ),
          Expanded(
            child: _aboutInstrument
                ? _AboutInstrument(session: widget.session, agents: list, footer: _footer(list.status))
                : AccountChooser(
                    session: widget.session,
                    builder: (context, account) => SingleChildScrollView(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          AssistantAsk(
                            session: widget.session,
                            agents: list,
                            subject: api.AssistantSubjectKind.ACCOUNT,
                            subjectId: account.accountId,
                          ),
                          ..._footer(list.status),
                        ],
                      ),
                    ),
                  ),
          ),
        ],
      );
    },
  );

  List<Widget> _footer(api.AssistantStatus status) => [
    const SizedBox(height: 24),
    const Text(Strings.assistantDecisions),
    const SizedBox(height: 8),
    Text(status.externalCallsEnabled ? Strings.assistantModel(status.model) : Strings.assistantRules),
    if (widget.session.me?.readsAudit ?? false)
      LoaderCard<api.AssistantUsage>(
        title: Strings.assistantUsage,
        loader: _usage,
        builder: (context, usage) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            ValueRow(Strings.month, usage.month),
            ValueRow(Strings.assistantAnswers, '${usage.runs}'),
            ValueRow(Strings.tokensUsed, '${usage.inputTokens + usage.outputTokens}'),
            ValueRow(Strings.tokensLeft, '${usage.tokensRemaining}'),
            if (usage.cost != null) ValueRow(Strings.assistantCost, Strings.money(usage.cost)),
          ],
        ),
      ),
  ];
}

class _AboutInstrument extends StatefulWidget {
  const _AboutInstrument({required this.session, required this.agents, required this.footer});

  final SessionController session;
  final api.AssistantAgentList agents;
  final List<Widget> footer;

  @override
  State<_AboutInstrument> createState() => _AboutInstrumentState();
}

class _AboutInstrumentState extends State<_AboutInstrument> {
  String? _instrumentId;

  @override
  Widget build(BuildContext context) {
    final id = _instrumentId;
    return SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (id == null)
            InstrumentSearch(session: widget.session, onPick: (picked) => setState(() => _instrumentId = picked))
          else ...[
            InstrumentBuilder(
              key: ValueKey(id),
              backend: widget.session.backend,
              id: id,
              builder: (context, instrument) => ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(instrument == null ? id : '${instrument.symbol} · ${instrument.venue}'),
                subtitle: instrument?.name == null ? null : Text(instrument!.name!),
                trailing: TextButton(
                  onPressed: () => setState(() => _instrumentId = null),
                  child: const Text(Strings.change),
                ),
              ),
            ),
            AssistantAsk(
              key: ValueKey('ask-$id'),
              session: widget.session,
              agents: widget.agents,
              subject: api.AssistantSubjectKind.INSTRUMENT,
              subjectId: id,
            ),
          ],
          ...widget.footer,
        ],
      ),
    );
  }
}

/// One decision explained from its signed record.
class ExplainDecisionScreen extends StatefulWidget {
  const ExplainDecisionScreen({super.key, required this.session, required this.decisionId});

  final SessionController session;
  final String decisionId;

  @override
  State<ExplainDecisionScreen> createState() => _ExplainDecisionScreenState();
}

class _ExplainDecisionScreenState extends State<ExplainDecisionScreen> {
  late final _agents = Loader(widget.session, widget.session.backend.assistantAgents);

  @override
  void initState() {
    super.initState();
    _agents.load();
  }

  @override
  void dispose() {
    _agents.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.assistant),
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: _agents,
        builder: (context, _) => switch (_agents.value?.$1) {
          final list? => SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: AssistantAsk(
              session: widget.session,
              agents: list,
              subject: api.AssistantSubjectKind.DECISION,
              subjectId: widget.decisionId,
            ),
          ),
          null => Center(
            child: _agents.failure == null
                ? const CircularProgressIndicator()
                : FailureView(failure: _agents.failure!, onRetry: _agents.load),
          ),
        },
      ),
    ),
  );
}

/// What can be asked about one subject, and the last answer.
class AssistantAsk extends StatefulWidget {
  const AssistantAsk({
    super.key,
    required this.session,
    required this.agents,
    required this.subject,
    required this.subjectId,
  });

  final SessionController session;
  final api.AssistantAgentList agents;
  final api.AssistantSubjectKind subject;
  final String subjectId;

  @override
  State<AssistantAsk> createState() => _AssistantAskState();
}

class _AssistantAskState extends State<AssistantAsk> {
  late final _asking = Submission(widget.session);
  late final _able = widget.agents.items.where((agent) => agent.subject == widget.subject).toList();
  final _question = TextEditingController();
  late api.AssistantAgentId? _agent = _able.firstOrNull?.agentId;
  api.AssistantRun? _run;

  @override
  void dispose() {
    _asking.dispose();
    _question.dispose();
    super.dispose();
  }

  Future<void> _ask(api.AssistantAgentId agent) async {
    FocusScope.of(context).unfocus();
    final question = _question.text.trim();
    // An earlier answer is not left standing as if it were the answer to this.
    setState(() {
      _agent = agent;
      _run = null;
    });
    final run = await _asking.send(
      (agent, question),
      (key) => widget.session.backend.askAssistant(
        api.AssistantRunRequest(
          agentId: agent,
          accountId: widget.subject == api.AssistantSubjectKind.ACCOUNT ? widget.subjectId : null,
          decisionId: widget.subject == api.AssistantSubjectKind.DECISION ? widget.subjectId : null,
          instrumentId: widget.subject == api.AssistantSubjectKind.INSTRUMENT ? widget.subjectId : null,
          question: question.isEmpty ? null : question,
        ),
        key: key,
      ),
    );
    if (mounted && run != null) setState(() => _run = run);
  }

  @override
  Widget build(BuildContext context) {
    final agent = _able.where((a) => a.agentId == _agent).firstOrNull;
    if (agent == null) return const Text(Strings.assistantNothing);
    final run = _run;
    return ListenableBuilder(
      listenable: _asking,
      builder: (context, _) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_able.length > 1)
            RadioGroup<api.AssistantAgentId>(
              groupValue: _agent,
              onChanged: (chosen) {
                if (!_asking.busy) setState(() => _agent = chosen);
              },
              child: Column(
                children: [
                  for (final a in _able)
                    RadioListTile(
                      contentPadding: EdgeInsets.zero,
                      value: a.agentId,
                      title: Text(Strings.assistantAgent(a.agentId)),
                      subtitle: Text(a.purpose),
                    ),
                ],
              ),
            )
          else ...[
            Text(Strings.assistantAgent(agent.agentId), style: Theme.of(context).textTheme.titleMedium),
            Text(agent.purpose),
          ],
          // Fixed rules cannot read a question, so none is asked for.
          if (widget.agents.status.externalCallsEnabled) ...[
            const SizedBox(height: 12),
            TextField(
              controller: _question,
              enabled: !_asking.busy,
              maxLength: 1000,
              minLines: 1,
              maxLines: 4,
              decoration: const InputDecoration(
                labelText: Strings.assistantQuestion,
                helperText: Strings.assistantQuestionHelp,
                helperMaxLines: 3,
                border: OutlineInputBorder(),
              ),
            ),
          ],
          const SizedBox(height: 12),
          FilledButton(
            onPressed: _asking.busy ? null : () => _ask(agent.agentId),
            child: Text(_asking.busy ? Strings.assistantReading : Strings.assistantAsk),
          ),
          if (_asking.failure != null) FailureView(failure: _asking.failure!, compact: true),
          if (run != null)
            AssistantAnswer(
              session: widget.session,
              run: run,
              canAsk: {for (final a in _able) a.agentId},
              onAsk: _asking.busy ? null : _ask,
            ),
        ],
      ),
    );
  }
}

/// One finished run: its statements, the records they cite, and what is missing and why.
class AssistantAnswer extends StatelessWidget {
  const AssistantAnswer({super.key, required this.session, required this.run, required this.canAsk, this.onAsk});

  final SessionController session;
  final api.AssistantRun run;
  final Set<api.AssistantAgentId> canAsk;
  final ValueChanged<api.AssistantAgentId>? onAsk;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Card(
      margin: const EdgeInsets.only(top: 16),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Expanded(child: Text(Strings.assistantAgent(run.agentId), style: theme.textTheme.titleMedium)),
                if (run.simulated) const SimulatedBadge(),
              ],
            ),
            Text(Strings.moment(run.createdAt), style: theme.textTheme.bodySmall),
            Text(run.notice, style: theme.textTheme.bodySmall),
            if (run.question != null) Text('${Strings.assistantQuestion}: ${run.question}'),
            if (run.injectionSuspected) const WarningNote(Strings.assistantInjection),
            if (run.status != api.AssistantRunStatus.COMPLETED)
              WarningNote([Strings.assistantStatus(run.status), ?run.statusDetail].join(' '))
            else if (run.statements.isEmpty)
              const Padding(padding: EdgeInsets.only(top: 12), child: Text(Strings.assistantNoStatements)),
            for (final statement in run.statements) _statement(context, statement),
            for (final withheld in run.withheld)
              WarningNote(Strings.assistantWithheld(withheld.count, withheld.reason)),
            for (final absence in run.absences) WarningNote(Strings.assistantAbsent(absence.operation, absence.reason)),
            if (run.sources.isNotEmpty) ...[
              const Divider(height: 32),
              Text(Strings.assistantSources, style: theme.textTheme.titleSmall),
              for (final source in run.sources) _Source(session: session, source: source),
            ],
          ],
        ),
      ),
    );
  }

  Widget _statement(BuildContext context, api.AssistantStatement statement) {
    final theme = Theme.of(context);
    final known = {for (final source in run.sources) source.sourceId};
    // Only a record that is part of this answer counts as a source.
    final cited = statement.sourceIds.where(known.contains).toList();
    final sourced = statement.basis == api.AssistantStatementBasisEnum.SOURCED && cited.isNotEmpty;
    final next = statement.suggestedAgent;
    return Padding(
      padding: const EdgeInsets.only(top: 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              // What nothing backs is never labelled a fact, whatever the model called it.
              if (sourced || statement.kind != api.AssistantStatementKind.FACT)
                StatusChip(Strings.assistantKind(statement.kind), color: theme.colorScheme.outline),
              if (!sourced) StatusChip(Strings.unverified, color: SemanticColors.of(context).warning),
            ],
          ),
          const SizedBox(height: 4),
          Text(statement.text, style: sourced ? null : const TextStyle(fontStyle: FontStyle.italic)),
          Text(sourced ? Strings.assistantCites(cited) : Strings.unverifiedDetail, style: theme.textTheme.bodySmall),
          if (next != null && canAsk.contains(next))
            TextButton(
              onPressed: onAsk == null ? null : () => onAsk!(next),
              child: Text(Strings.assistantAskNext(next)),
            ),
        ],
      ),
    );
  }
}

/// A record behind the answer: its values as they were read, and the record itself where the
/// app has a screen for it.
class _Source extends StatelessWidget {
  const _Source({required this.session, required this.source});

  final SessionController session;
  final api.AssistantSource source;

  Widget? _record() {
    final path = Uri.tryParse(source.link)?.pathSegments ?? const [];
    return switch (path) {
      ['v1', 'orders', final id] => OrderScreen(session: session, orderId: id),
      ['v1', 'decisions', final id, ...] => DecisionScreen(session: session, decisionId: id),
      _ => null,
    };
  }

  @override
  Widget build(BuildContext context) {
    final record = _record();
    final small = Theme.of(context).textTheme.bodySmall;
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      childrenPadding: const EdgeInsets.only(bottom: 12),
      expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
      title: Text('${source.sourceId} · ${source.title}'),
      children: [
        for (final field in source.fields) ValueRow(Strings.humanise(field.name), field.value),
        if (source.textWithheld ?? false) const WarningNote(Strings.assistantTextWithheld),
        Text(Strings.assistantReadAt(source.fetchedAt), style: small),
        SelectableText(source.link, style: small),
        if (record != null)
          TextButton(
            onPressed: () => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => record)),
            child: const Text(Strings.assistantOpenRecord),
          ),
      ],
    );
  }
}
