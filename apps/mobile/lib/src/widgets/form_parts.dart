import 'package:material_ui/material_ui.dart';

import '../brand/app_theme.dart';

/// A label on the left and its value on the right. Long values wrap.
class ValueRow extends StatelessWidget {
  const ValueRow(this.label, this.value, {super.key});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(flex: 3, child: Text(label)),
        const SizedBox(width: 12),
        Expanded(
          flex: 2,
          child: Text(
            value,
            textAlign: TextAlign.end,
            style: const TextStyle(fontWeight: FontWeight.w600, fontFeatures: [FontFeature.tabularFigures()]),
          ),
        ),
      ],
    ),
  );
}

/// A list entry with figures at its end. On a small phone or with large text there is no room
/// beside the title, so the figures go below it instead of being cut off.
class FigureTile extends StatelessWidget {
  const FigureTile({super.key, required this.title, this.subtitle, this.figures, this.dense, this.onTap});

  final Widget title;
  final Widget? subtitle;
  final Widget? figures;
  final bool? dense;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final needed = MediaQuery.textScalerOf(context).scale(16) * 20;
    return LayoutBuilder(
      builder: (context, room) {
        final below = figures != null && room.maxWidth < needed;
        return ListTile(
          dense: dense,
          onTap: onTap,
          title: title,
          subtitle: below
              ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [?subtitle, figures!])
              : subtitle,
          trailing: below ? null : figures,
        );
      },
    );
  }
}

/// One statement of several.
class BulletLine extends StatelessWidget {
  const BulletLine(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 4),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const ExcludeSemantics(child: Text('•  ')),
        Expanded(child: Text(text)),
      ],
    ),
  );
}

/// The server's line about figures that come from a provider whose prices may not be passed on.
/// It stays with the figures wherever they are shown, and there is nothing to show without one.
class SharingNotice extends StatelessWidget {
  const SharingNotice(this.text, {super.key});

  final String? text;

  @override
  Widget build(BuildContext context) => text == null
      ? const SizedBox.shrink()
      : Padding(
          padding: const EdgeInsets.symmetric(vertical: 4),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Icon(Icons.lock_outline, size: 18),
              const SizedBox(width: 8),
              Expanded(child: Text(text!, style: Theme.of(context).textTheme.bodySmall)),
            ],
          ),
        );
}

/// Something the reader must not miss. The icon and words carry it, not the colour alone.
class WarningNote extends StatelessWidget {
  const WarningNote(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 8),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(Icons.warning_amber, color: SemanticColors.of(context).warning),
        const SizedBox(width: 8),
        Expanded(child: Text(text)),
      ],
    ),
  );
}

class StatusChip extends StatelessWidget {
  const StatusChip(this.text, {super.key, required this.color});

  final String text;
  final Color color;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
    decoration: BoxDecoration(
      border: Border.all(color: color),
      borderRadius: BorderRadius.circular(6),
    ),
    child: Text(text, style: Theme.of(context).textTheme.labelSmall?.copyWith(fontWeight: FontWeight.w600)),
  );
}

ButtonStyle dangerButton(BuildContext context) => FilledButton.styleFrom(
  backgroundColor: Theme.of(context).colorScheme.error,
  foregroundColor: Theme.of(context).colorScheme.onError,
);
