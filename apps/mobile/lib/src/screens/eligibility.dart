import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../brand/app_theme.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';

/// What the platform permits for each kind of market, and why not.
///
/// It is the table the risk engine refuses by. It says nothing about the law, and the screen
/// says so for as long as nobody qualified has confirmed it.
class EligibilitySection extends StatefulWidget {
  const EligibilitySection({super.key, required this.session});

  final SessionController session;

  @override
  State<EligibilitySection> createState() => _EligibilitySectionState();
}

class _EligibilitySectionState extends State<EligibilitySection> {
  late final _matrix = Loader(widget.session, widget.session.backend.eligibility);

  @override
  void initState() {
    super.initState();
    _matrix.load();
  }

  @override
  void dispose() {
    _matrix.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _matrix.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.eligibilityIntro),
          LoaderCard<api.EligibilityMatrix>(title: Strings.eligibility, loader: _matrix, builder: _table),
        ],
      ),
    ),
  );

  Widget _table(BuildContext context, api.EligibilityMatrix matrix) {
    final byClass = <api.AssetClass, List<api.EligibilityRule>>{};
    for (final rule in matrix.items) {
      (byClass[rule.assetClass] ??= []).add(rule);
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (matrix.legalReview != api.LegalReview.CONFIRMED) const WarningNote(Strings.notLegalAdvice),
        for (final MapEntry(key: kind, value: rules) in byClass.entries)
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            childrenPadding: const EdgeInsets.only(bottom: 12),
            expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
            title: Text(Strings.assetClass(kind)),
            subtitle: Text(Strings.permittedWays(rules.where((rule) => rule.allowed).length, rules.length)),
            children: [for (final rule in rules) _rule(context, rule)],
          ),
        Text(Strings.tableVersion(matrix.version), style: Theme.of(context).textTheme.bodySmall),
      ],
    );
  }

  Widget _rule(BuildContext context, api.EligibilityRule rule) {
    final colors = SemanticColors.of(context);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '${Strings.modeName(rule.mode)} · ${Strings.priceKind(rule.prices)}',
            style: const TextStyle(fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 4),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            children: [
              StatusChip(
                rule.allowed ? Strings.permitted : Strings.refused,
                color: rule.allowed ? colors.positive : colors.negative,
              ),
              if (rule.legalReview != api.LegalReview.CONFIRMED)
                StatusChip(Strings.legallyUnconfirmed, color: colors.warning),
            ],
          ),
          const SizedBox(height: 4),
          Text(rule.explanation),
          if (rule.needs.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(Strings.needsConfirming, style: Theme.of(context).textTheme.bodySmall),
            for (final need in rule.needs) Text('• $need'),
          ],
        ],
      ),
    );
  }
}
