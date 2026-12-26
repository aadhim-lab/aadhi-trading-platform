import 'package:material_ui/material_ui.dart';

import '../strings.dart';

/// A strategy written out as code, for a person who reads code. It is text; nothing runs it.
class StrategyCode extends StatelessWidget {
  const StrategyCode(this.code, {super.key});

  final String? code;

  @override
  Widget build(BuildContext context) {
    final text = code;
    if (text == null) return const SizedBox.shrink();
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      title: const Text(Strings.rulesAsCode),
      children: [
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.only(bottom: 12),
          child: SelectableText(text, style: Theme.of(context).textTheme.bodySmall?.copyWith(fontFamily: 'monospace')),
        ),
      ],
    );
  }
}
