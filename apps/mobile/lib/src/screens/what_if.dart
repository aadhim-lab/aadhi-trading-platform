import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import 'replay_run.dart';

enum _Choice {
  nothing(Strings.doNothing),
  quantity(Strings.anotherQuantity),
  half(Strings.halfTheMove);

  const _Choice(this.label);

  final String label;
}

/// What another choice would have decided, from what was known at the time. What it works out
/// is an estimate and stands under its own heading, apart from what the record says.
class WhatIfCard extends StatefulWidget {
  const WhatIfCard({super.key, required this.session, required this.decisionId});

  final SessionController session;
  final String decisionId;

  @override
  State<WhatIfCard> createState() => _WhatIfCardState();
}

class _WhatIfCardState extends State<WhatIfCard> with ReplayRun<WhatIfCard> {
  final _quantity = TextEditingController();
  _Choice _choice = _Choice.nothing;
  bool _missing = false;

  @override
  SessionController get session => widget.session;

  @override
  void dispose() {
    _quantity.dispose();
    super.dispose();
  }

  Future<void> _ask() async {
    final typed = TypedNumber.clean(_quantity.text);
    final missing = _choice == _Choice.quantity && !TypedNumber.isPositive(typed);
    setState(() => _missing = missing);
    if (missing) return;
    const changed = api.ReplayAlternativeKindEnum.CHANGED_INPUTS;
    final alternative = switch (_choice) {
      _Choice.nothing => api.ReplayAlternative(kind: api.ReplayAlternativeKindEnum.NO_TRADE),
      _Choice.quantity => api.ReplayAlternative(kind: changed, quantity: typed),
      _Choice.half => api.ReplayAlternative(kind: changed, expectedMoveShare: '0.5'),
    };
    final id = widget.decisionId;
    await run((id, _choice, typed), (key) => session.backend.whatIf(id, alternative, key: key));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Card(
      margin: const EdgeInsets.only(top: 16),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: submission,
          builder: (context, _) => Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(Strings.whatIf, style: theme.textTheme.titleMedium),
              const SizedBox(height: 8),
              const Text(Strings.whatIfIntro),
              const SizedBox(height: 16),
              DropdownButtonFormField<_Choice>(
                initialValue: _choice,
                isExpanded: true,
                decoration: const InputDecoration(labelText: Strings.insteadOfDecided, border: OutlineInputBorder()),
                items: [
                  for (final choice in _Choice.values) DropdownMenuItem(value: choice, child: Text(choice.label)),
                ],
                onChanged: busy ? null : (choice) => setState(() => _choice = choice ?? _choice),
              ),
              if (_choice == _Choice.quantity) ...[
                const SizedBox(height: 16),
                TextField(
                  controller: _quantity,
                  enabled: !busy,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: InputDecoration(
                    labelText: Strings.quantityLabel,
                    errorText: _missing ? Strings.quantityAboveZero : null,
                    border: const OutlineInputBorder(),
                  ),
                ),
              ],
              if (runFailure case final failure?) FailureView(failure: failure, compact: true),
              const SizedBox(height: 8),
              OutlinedButton(onPressed: busy ? null : _ask, child: const Text(Strings.workItOut)),
              if (busy) const LinearProgressIndicator(minHeight: 2),
              if (job case final found? when !busy) ..._answer(theme, found),
            ],
          ),
        ),
      ),
    );
  }

  static String _decision(api.DecisionCode? code) => code == null ? Strings.notKnown : Strings.decisionCode(code);

  static String _money(api.Money? money) => money == null ? Strings.notKnown : Strings.signedMoney(money).$1;

  List<Widget> _answer(ThemeData theme, api.ScenarioJob job) {
    final found = job.counterfactual;
    final expected = job.results?.expected;
    final instead = job.results?.hypothetical;
    if (found == null || expected == null || instead == null || !instead.available) {
      return [
        const SizedBox(height: 16),
        Semantics(liveRegion: true, child: const WarningNote(Strings.whatIfNotWorkedOut)),
        if (job.detail case final detail?) Text(detail),
      ];
    }
    final fill = found.fillEstimate;
    final asked = fill.requestedQuantity;
    return [
      const SizedBox(height: 16),
      Semantics(
        liveRegion: true,
        child: Text(
          found.decisionChanged ?? false ? Strings.wouldDecideOtherwise : Strings.wouldDecideTheSame,
          style: const TextStyle(fontWeight: FontWeight.w600),
        ),
      ),
      if (found.decisionChanged ?? false)
        for (final reason in found.reasonCodes) Text(Strings.reasonCodeText(reason.toString())),
      SharingNotice(job.sharingNotice),
      const SizedBox(height: 12),
      Text(Strings.recordedThen, style: theme.textTheme.titleSmall),
      ValueRow(Strings.rulesDecision, _decision(job.originalDecisionCode)),
      ValueRow(Strings.expectedAfterCosts, _money(expected.netEdge)),
      ValueRow(Strings.marginForDoubt, _money(expected.conservativeNetEdge)),
      const SizedBox(height: 12),
      Text(Strings.hypothetical, style: theme.textTheme.titleSmall),
      ValueRow(Strings.rulesDecision, _decision(instead.decisionCode)),
      ValueRow(Strings.expectedAfterCosts, _money(instead.netEdge)),
      ValueRow(Strings.marginForDoubt, _money(instead.conservativeNetEdge)),
      if (asked != null) ...[
        ValueRow(
          Strings.estimatedCosts,
          found.estimatedCost == null ? Strings.notKnown : Strings.money(found.estimatedCost),
        ),
        ValueRow(
          Strings.couldBeFilled,
          Strings.outOf(Strings.amount(fill.fillableQuantity ?? '0'), Strings.amount(asked)),
        ),
      ],
      const SizedBox(height: 8),
      WarningNote('${found.label}. ${instead.statement}'),
      for (final limit in found.limits)
        Padding(
          padding: const EdgeInsets.only(top: 4),
          child: Text(limit, style: theme.textTheme.bodySmall),
        ),
    ];
  }
}
