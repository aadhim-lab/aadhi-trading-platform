import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strategies/goal.dart';
import '../strategies/spec.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import '../widgets/strategy_code.dart';
import 'emergency_stop.dart';
import 'order_ticket.dart';

class _Frame extends StatelessWidget {
  const _Frame({required this.session, required this.title, required this.children});

  final SessionController session;
  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(title),
      actions: [EmergencyStopAction(session: session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: children),
      ),
    ),
  );
}

class _Risks extends StatelessWidget {
  const _Risks(this.risks);

  final List<String> risks;

  @override
  Widget build(BuildContext context) => WarningNote([Strings.whenItLoses, ...risks].join('\n'));
}

/// Chooses a template or the person's own words. Closes with the new strategy's ID.
class NewStrategyScreen extends StatefulWidget {
  const NewStrategyScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<NewStrategyScreen> createState() => _NewStrategyScreenState();
}

class _NewStrategyScreenState extends State<NewStrategyScreen> {
  late final _templates = Loader(widget.session, widget.session.backend.strategyTemplates);

  @override
  void initState() {
    super.initState();
    _templates.load();
  }

  @override
  void dispose() {
    _templates.dispose();
    super.dispose();
  }

  Future<void> _use(api.StrategyTemplate? template) async {
    final created = await Navigator.of(context).push(
      MaterialPageRoute<String>(
        builder: (_) => _NewStrategyForm(
          session: widget.session,
          template: template,
          options: _templates.value?.$1 ?? api.StrategyTemplateList(items: []),
        ),
      ),
    );
    if (mounted && created != null) Navigator.of(context).pop(created);
  }

  @override
  Widget build(BuildContext context) => _Frame(
    session: widget.session,
    title: Strings.newStrategy,
    children: [
      const Text(Strings.newStrategyIntro),
      ListenableBuilder(
        listenable: _templates,
        builder: (context, _) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (_templates.failure != null) FailureView(failure: _templates.failure!, onRetry: _templates.load),
            if (_templates.loading) const LinearProgressIndicator(minHeight: 2),
            for (final template in _templates.value?.$1.items ?? const <api.StrategyTemplate>[])
              _choice(
                context,
                title: template.title,
                detail: template.description,
                risks: template.risks,
                button: Strings.useThis,
                onPressed: () => _use(template),
              ),
          ],
        ),
      ),
      _choice(
        context,
        title: Strings.ownWords,
        detail: Strings.ownWordsDetail,
        button: Strings.describeRules,
        onPressed: () => _use(null),
      ),
    ],
  );

  Widget _choice(
    BuildContext context, {
    required String title,
    required String detail,
    required String button,
    required VoidCallback onPressed,
    List<String> risks = const [],
  }) => Card(
    margin: const EdgeInsets.only(top: 16),
    child: Padding(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(title, style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 8),
          Text(detail),
          if (risks.isNotEmpty) _Risks(risks),
          const SizedBox(height: 8),
          OutlinedButton(onPressed: onPressed, child: Text(button)),
        ],
      ),
    ),
  );
}

class _NewStrategyForm extends StatefulWidget {
  const _NewStrategyForm({required this.session, required this.template, required this.options});

  final SessionController session;
  final api.StrategyTemplateList options;

  /// Null for rules in the person's own words.
  final api.StrategyTemplate? template;

  @override
  State<_NewStrategyForm> createState() => _NewStrategyFormState();
}

class _NewStrategyFormState extends State<_NewStrategyForm> {
  final _name = TextEditingController();
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _name.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _save(api.StrategyPreview preview) async {
    final backend = widget.session.backend;
    final name = _name.text.trim();
    final spec = preview.spec!;
    final created = await _submission.send(
      (name, preview.specHash),
      (key) => backend.createStrategy(
        api.StrategyCreate(name: name, kind: preview.kind!, spec: spec),
        key: key,
      ),
    );
    if (created == null) return;
    // A test needs a saved version. If this step fails, the strategy's screen offers it again.
    final id = created.strategyId;
    await _submission.send((id, 1), (key) => backend.createStrategyVersion(id, spec, key: key));
    if (mounted) Navigator.of(context).pop(id);
  }

  @override
  Widget build(BuildContext context) {
    final template = widget.template;
    return _Frame(
      session: widget.session,
      title: Strings.newStrategy,
      children: [
        Text(template?.title ?? Strings.ownWords, style: Theme.of(context).textTheme.titleLarge),
        if (template != null) _Risks(template.risks),
        const SizedBox(height: 8),
        TextField(
          controller: _name,
          inputFormatters: [LengthLimitingTextInputFormatter(80)],
          decoration: const InputDecoration(labelText: Strings.name, border: OutlineInputBorder()),
        ),
        const SizedBox(height: 16),
        _RulesForm(
          session: widget.session,
          template: template,
          options: widget.options,
          initial: template?.spec ?? const {},
          fresh: true,
          submission: _submission,
          saveLabel: Strings.saveStrategy,
          name: _name,
          onSave: _save,
        ),
      ],
    );
  }
}

/// New rules for a strategy, saved as its next version. The old version and its tests stay.
class ChangeRulesScreen extends StatefulWidget {
  const ChangeRulesScreen({super.key, required this.session, required this.strategy});

  final SessionController session;
  final api.Strategy strategy;

  @override
  State<ChangeRulesScreen> createState() => _ChangeRulesScreenState();
}

class _ChangeRulesScreenState extends State<ChangeRulesScreen> {
  late final _templates = Loader(widget.session, widget.session.backend.strategyTemplates);
  late final _submission = Submission(widget.session);

  @override
  void initState() {
    super.initState();
    _templates.load();
  }

  @override
  void dispose() {
    _templates.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _save(api.StrategyPreview preview) async {
    final id = widget.strategy.strategyId;
    final saved = await _submission.send(
      preview.specHash ?? '',
      (key) => widget.session.backend.createStrategyVersion(id, preview.spec!, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => _Frame(
    session: widget.session,
    title: Strings.changeTheRules,
    children: [
      Text(widget.strategy.name, style: Theme.of(context).textTheme.titleLarge),
      const Text(Strings.changeRulesNote),
      LoaderCard<api.StrategyTemplateList>(title: Strings.theRules, loader: _templates, builder: _form),
    ],
  );

  Widget _form(BuildContext context, api.StrategyTemplateList templates) {
    final spec = widget.strategy.draftSpec;
    final template = templateOf(templates.items, widget.strategy.kind, spec);
    if (template == null || spec == null) return const Text(Strings.cannotChangeRules);
    return _RulesForm(
      session: widget.session,
      options: templates,
      template: api.StrategyTemplate(
        templateId: template.templateId,
        kind: template.kind,
        title: template.title,
        description: template.description,
        spec: template.spec,
        // Only the values these rules have: rules written in words can differ from the template.
        parameters: [
          for (final parameter in template.parameters)
            if (parameter.path == 'interval' || parameter.path.startsWith('risk.') || hasPath(spec, parameter.path))
              parameter,
        ],
      ),
      initial: spec,
      fresh: false,
      submission: _submission,
      saveLabel: Strings.saveNewVersion,
      onSave: _save,
    );
  }
}

/// The values of the rules, or a description of them; then the rules as the server reads them;
/// then saving, which is offered only for rules the server accepted.
class _RulesForm extends StatefulWidget {
  const _RulesForm({
    required this.session,
    required this.template,
    required this.options,
    required this.initial,
    required this.fresh,
    required this.submission,
    required this.saveLabel,
    required this.onSave,
    this.name,
  });

  final SessionController session;
  final api.StrategyTemplate? template;
  final api.StrategyTemplateList options;
  final Spec initial;

  /// The rules are a template's own, whose weights name instruments that do not exist. A new
  /// strategy also says what it is for; one saved before goals existed may go without.
  final bool fresh;
  final Submission submission;
  final String saveLabel;
  final Future<void> Function(api.StrategyPreview preview) onSave;

  /// The name to save under, when one is needed.
  final TextEditingController? name;

  @override
  State<_RulesForm> createState() => _RulesFormState();
}

class _RulesFormState extends State<_RulesForm> {
  final _words = TextEditingController();
  late final List<api.StrategyParameter> _parameters = [
    for (final parameter in widget.template?.parameters ?? const <api.StrategyParameter>[])
      if (parameter.path != weightsPath) parameter,
  ];
  late final _texts = {
    for (final parameter in _parameters) parameter.path: TextEditingController(text: parameter.textIn(widget.initial)),
  };
  late final _goal = widget.fresh
      ? GoalForm(widget.options, objective: _usualObjective)
      : GoalForm.of(widget.options, widget.initial);
  Map<String, TextEditingController>? _weights;
  api.StrategyPreview? _preview;
  ApiFailure? _failure;
  bool _checking = false;

  api.StrategyObjective? get _usualObjective => switch (widget.template) {
    null => null,
    final template => template.objective ?? usualObjective(template.kind, widget.options),
  };

  @override
  void initState() {
    super.initState();
    if (readWeights(widget.initial) case final given?) {
      _weights = {
        if (!widget.fresh)
          for (final MapEntry(:key, :value) in given.entries) key: TextEditingController(text: value),
      };
    }
  }

  @override
  void dispose() {
    for (final text in [_words, ..._texts.values, ...?_weights?.values]) {
      text.dispose();
    }
    _goal.dispose();
    super.dispose();
  }

  /// Changed rules have not been read by the server yet.
  void _edited() => setState(() {
    _preview = null;
    _failure = null;
  });

  String? _problem(api.StrategyParameter parameter) =>
      parameter.problemWith(_texts[parameter.path]!.text, required: parameter.requiredIn(widget.initial));

  bool get _goalSaid => !_goal.offered || _goal.complete || !widget.fresh && _goal.isEmpty;

  bool get _ready {
    if (widget.template == null) return _words.text.trim().isNotEmpty && _goal.sound;
    if (!_goalSaid) return false;
    final weights = _weights;
    return _parameters.every((parameter) => _problem(parameter) == null) &&
        (weights == null ||
            weights.isNotEmpty && weights.values.every((t) => TypedNumber.isPositive(TypedNumber.clean(t.text))));
  }

  Spec _spec() {
    // The form states the goal anew; without a form for it, the rules keep the one they have.
    var spec = _goal.offered ? writePath(widget.initial, goalPath, null) : widget.initial;
    for (final parameter in _parameters) {
      spec = writePath(spec, parameter.path, parameter.valueOf(_texts[parameter.path]!.text));
    }
    if (_weights case final weights?) {
      spec = writePath(spec, weightsPath, {
        for (final MapEntry(:key, :value) in weights.entries) key: TypedNumber.clean(value.text),
      });
    }
    return spec;
  }

  Future<void> _check() async {
    setState(() {
      _checking = true;
      _failure = null;
    });
    final backend = widget.session.backend;
    final template = widget.template;
    api.StrategyPreview? preview;
    ApiFailure? failure;
    try {
      preview = await (template == null
          ? backend.previewWords(_words.text.trim(), goal: _goal.isEmpty ? null : _goal.goal)
          : backend.previewRules(template.kind, _spec(), goal: _goal.complete ? _goal.goal : null));
    } on ApiFailure catch (error) {
      failure = error;
      widget.session.reportFailure(error);
    }
    if (!mounted) return;
    setState(() {
      _checking = false;
      if (preview != null && preview.issues.every((issue) => issue.code != 'goal_differs')) _goal.read(preview.goal);
      _preview = preview;
      _failure = failure;
    });
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([widget.submission, widget.name]),
    builder: (context, _) {
      final locked = _checking || widget.submission.busy;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (widget.template == null)
            TextField(
              controller: _words,
              enabled: !locked,
              minLines: 4,
              maxLines: 10,
              inputFormatters: [LengthLimitingTextInputFormatter(4000)],
              onChanged: (_) {
                _goal.forget();
                _edited();
              },
              decoration: const InputDecoration(
                labelText: Strings.theRules,
                helperText: Strings.rulesHint,
                helperMaxLines: 5,
                alignLabelWithHint: true,
                border: OutlineInputBorder(),
              ),
            ),
          if (_goal.offered) ..._goalFields(context, locked: locked),
          if (_weights != null) ..._weightFields(context, _weights!, locked: locked),
          for (final parameter in _parameters) _field(parameter, locked: locked),
          if (_tuned() case final tuned when tuned.isNotEmpty)
            Text(Strings.tries(tuned), style: Theme.of(context).textTheme.bodySmall),
          ..._checkAndSave(context, locked: locked),
        ],
      );
    },
  );

  List<Widget> _goalFields(BuildContext context, {required bool locked}) {
    final small = Theme.of(context).textTheme.bodySmall;
    final objectives = widget.options.objectives;
    final unit = _goal.currency == null ? '' : ' (${_goal.currency})';
    Widget choice<T extends Object>(
      String label,
      T? value,
      Map<T, String> items,
      void Function(T?) set, {
      String? help,
    }) => Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: DropdownButtonFormField<T>(
        key: ValueKey((label, value)),
        initialValue: value,
        isExpanded: true,
        decoration: InputDecoration(
          labelText: label,
          helperText: help,
          helperMaxLines: 3,
          border: const OutlineInputBorder(),
        ),
        items: [
          for (final MapEntry(:key, value: text) in items.entries)
            DropdownMenuItem(
              value: key,
              child: Text(text, overflow: TextOverflow.ellipsis),
            ),
        ],
        onChanged: locked
            ? null
            : (picked) {
                set(picked);
                _edited();
              },
      ),
    );
    Widget amount(String label, TextEditingController text, String? problem) => Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: TextField(
        controller: text,
        enabled: !locked,
        keyboardType: const TextInputType.numberWithOptions(decimal: true),
        decoration: InputDecoration(labelText: '$label$unit', border: const OutlineInputBorder(), errorText: problem),
        onChanged: (_) => _edited(),
      ),
    );
    return [
      const SizedBox(height: 8),
      Text(Strings.goalTitle, style: Theme.of(context).textTheme.titleSmall),
      if (widget.template == null) Text(Strings.goalFromWords, style: small),
      const SizedBox(height: 12),
      choice(
        Strings.goalObjective,
        _goal.objective,
        {for (final option in objectives) option.objective: option.title},
        (picked) => _goal.objective = picked,
        help: objectives.where((option) => option.objective == _goal.objective).firstOrNull?.description,
      ),
      choice(Strings.goalMarket, _goal.market, {
        for (final option in widget.options.markets) option.market: option.title,
      }, (picked) => _goal.market = picked),
      if (_goal.currencies.length > 1)
        choice(Strings.goalCurrency, _goal.currency, {
          for (final currency in _goal.currencies) currency: currency,
        }, (picked) => _goal.currency = picked),
      amount(Strings.goalCapital, _goal.capital, _goal.capitalProblem),
      amount(Strings.goalLoss, _goal.loss, _goal.lossProblem),
      Text(Strings.goalNote, style: small),
      const SizedBox(height: 16),
    ];
  }

  List<String> _tuned() => [
    for (final MapEntry(:key, :value) in readTunable(widget.initial).entries)
      '${_parameters.where((p) => p.path == key).firstOrNull?.label ?? Strings.parameterName(key)}: $value',
  ];

  Widget _field(api.StrategyParameter parameter, {required bool locked}) {
    final text = _texts[parameter.path]!;
    final decoration = InputDecoration(
      labelText: parameter.fieldLabel,
      helperText: parameter.help,
      helperMaxLines: 3,
      border: const OutlineInputBorder(),
      errorText: _problem(parameter),
    );
    return Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: parameter.isChoice
          ? DropdownButtonFormField<String>(
              initialValue: parameter.choices.contains(text.text) ? text.text : null,
              isExpanded: true,
              decoration: decoration,
              items: [for (final choice in parameter.choices) DropdownMenuItem(value: choice, child: Text(choice))],
              onChanged: locked
                  ? null
                  : (choice) {
                      text.text = choice ?? text.text;
                      _edited();
                    },
            )
          : TextField(
              controller: text,
              enabled: !locked,
              keyboardType: TextInputType.numberWithOptions(decimal: !parameter.isInteger),
              decoration: decoration,
              onChanged: (_) => _edited(),
            ),
    );
  }

  List<Widget> _weightFields(
    BuildContext context,
    Map<String, TextEditingController> weights, {
    required bool locked,
  }) => [
    Text(Strings.targetShares, style: Theme.of(context).textTheme.titleSmall),
    for (final MapEntry(key: id, value: text) in weights.entries)
      Padding(
        key: ValueKey(id),
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Row(
          children: [
            Expanded(
              child: InstrumentBuilder(
                backend: widget.session.backend,
                id: id,
                builder: (context, instrument) => Text(instrument?.symbol ?? id),
              ),
            ),
            SizedBox(
              width: 120,
              child: TextField(
                controller: text,
                enabled: !locked,
                keyboardType: const TextInputType.numberWithOptions(decimal: true),
                decoration: const InputDecoration(
                  labelText: Strings.share,
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                onChanged: (_) => _edited(),
              ),
            ),
            TextButton(
              onPressed: locked
                  ? null
                  : () {
                      weights.remove(id);
                      _edited();
                    },
              child: const Text(Strings.remove),
            ),
          ],
        ),
      ),
    if (!locked)
      InstrumentSearch(
        session: widget.session,
        onPick: (id) {
          weights.putIfAbsent(id, TextEditingController.new);
          _edited();
        },
      ),
    Text(Strings.restInCash, style: Theme.of(context).textTheme.bodySmall),
    const SizedBox(height: 16),
  ];

  List<Widget> _checkAndSave(BuildContext context, {required bool locked}) {
    final preview = _preview;
    final accepted = preview != null && preview.valid && preview.spec != null && preview.kind != null;
    final named = widget.name == null || widget.name!.text.trim().isNotEmpty;
    final failure = _failure ?? widget.submission.failure;
    // In words, what counts is what the server read back: a field may have been left unsent.
    final stated = widget.template != null || !_goal.offered || isWholeGoal(preview?.goal);
    return [
      const SizedBox(height: 8),
      if (preview != null)
        Semantics(
          liveRegion: true,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                preview.valid ? Strings.rulesRead : Strings.rulesUnusable,
                style: const TextStyle(fontWeight: FontWeight.w600),
              ),
              if (preview.summary case final summary?) Text(Strings.readableSummary(summary)),
              StrategyCode(preview.code),
              for (final issue in preview.issues)
                Text(issue.message, style: TextStyle(color: Theme.of(context).colorScheme.error)),
              if (preview.cautions.isNotEmpty) WarningNote([Strings.lookAtThis, ...preview.cautions].join('\n')),
              if (preview.notUnderstood.isNotEmpty)
                WarningNote([Strings.notUnderstood, ...preview.notUnderstood].join('\n')),
            ],
          ),
        ),
      if (failure != null) FailureView(failure: failure, compact: true),
      const SizedBox(height: 8),
      if (accepted && !stated) const Text(Strings.goalMissing),
      if (accepted && stated) ...[
        FilledButton(onPressed: locked || !named ? null : () => widget.onSave(preview), child: Text(widget.saveLabel)),
        if (!named) const Text(Strings.nameToSave),
      ] else
        FilledButton(onPressed: locked || !_ready ? null : _check, child: const Text(Strings.checkRules)),
      if (locked) const LinearProgressIndicator(minHeight: 2),
    ];
  }
}
