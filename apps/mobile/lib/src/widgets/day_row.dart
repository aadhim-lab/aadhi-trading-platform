import 'package:material_ui/material_ui.dart';

import '../strings.dart';

/// A day to choose, held as its midnight UTC. Null means no day.
class DayRow extends StatelessWidget {
  const DayRow(
    this.label,
    this.value,
    this.onChanged, {
    super.key,
    this.clearable = false,
    this.firstDay,
    this.lastDay,
  });

  final String label;
  final DateTime? value;
  final ValueChanged<DateTime?>? onChanged;
  final bool clearable;

  /// Without them any day up to today can be chosen.
  final DateTime? firstDay;
  final DateTime? lastDay;

  static DateTime today() {
    final now = DateTime.now().toUtc();
    return DateTime.utc(now.year, now.month, now.day);
  }

  Future<void> _pick(BuildContext context) async {
    final picked = await showDatePicker(
      context: context,
      initialDate: value ?? today(),
      firstDate: firstDay ?? DateTime.utc(2000),
      lastDate: lastDay ?? today(),
    );
    if (context.mounted && picked != null) {
      onChanged?.call(DateTime.utc(picked.year, picked.month, picked.day));
    }
  }

  @override
  Widget build(BuildContext context) => Wrap(
    // With large text the buttons go below the label.
    alignment: WrapAlignment.spaceBetween,
    crossAxisAlignment: WrapCrossAlignment.center,
    children: [
      Text(label),
      Wrap(
        children: [
          if (clearable && value != null)
            TextButton(
              onPressed: onChanged == null ? null : () => onChanged!(null),
              child: const Text(Strings.clearDay),
            ),
          OutlinedButton(
            key: ValueKey(label),
            onPressed: onChanged == null ? null : () => _pick(context),
            child: Text(value == null ? Strings.anyDay : Strings.day(value!)),
          ),
        ],
      ),
    ],
  );
}
