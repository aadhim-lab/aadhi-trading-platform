import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/day_row.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';

/// How much the workspace used, per day. Counts only: there are no plans or prices.
class UsageSection extends StatefulWidget {
  const UsageSection({super.key, required this.session});

  final SessionController session;

  @override
  State<UsageSection> createState() => _UsageSectionState();
}

class _UsageSectionState extends State<UsageSection> {
  int _days = 30;
  late final _usage = Loader(widget.session, () {
    final today = DayRow.today();
    return widget.session.backend.usage(today.subtract(Duration(days: _days - 1)), today);
  });

  @override
  void initState() {
    super.initState();
    _usage.load();
  }

  @override
  void dispose() {
    _usage.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _usage.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.usageIntro),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              for (final days in const [7, 30, 90])
                ChoiceChip(
                  label: Text(Strings.lastDays(days)),
                  selected: _days == days,
                  onSelected: (_) {
                    setState(() => _days = days);
                    _usage.load();
                  },
                ),
            ],
          ),
          LoaderCard<api.Usage>(title: Strings.usage, loader: _usage, builder: _counts),
        ],
      ),
    ),
  );

  Widget _counts(BuildContext context, api.Usage usage) {
    final theme = Theme.of(context);
    final byDay = <String, List<api.UsageDay>>{};
    for (final row in usage.days) {
      (byDay[Strings.day(row.day)] ??= []).add(row);
    }
    final days = byDay.keys.toList()..sort((a, b) => b.compareTo(a));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(Strings.usagePeriod(usage.from, usage.to), style: theme.textTheme.bodySmall),
        for (final total in usage.totals) ValueRow(Strings.usageMeter(total.meter), '${total.quantity}'),
        const Divider(height: 24),
        if (days.isEmpty) const Text(Strings.nothingCounted),
        for (final day in days) ...[
          const SizedBox(height: 8),
          Text(day, style: theme.textTheme.titleSmall),
          for (final row in byDay[day]!) ValueRow(Strings.usageMeter(row.meter), '${row.quantity}'),
        ],
      ],
    );
  }
}
