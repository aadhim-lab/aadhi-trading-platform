import 'package:material_ui/material_ui.dart';

import '../guide.dart';
import '../strings.dart';

/// docs/user-guide.md, the same text as on the web and on GitHub. Each section opens on a tap.
class UserGuideSection extends StatefulWidget {
  const UserGuideSection({super.key});

  @override
  State<UserGuideSection> createState() => _UserGuideSectionState();
}

class _UserGuideSectionState extends State<UserGuideSection> {
  Future<Guide>? _guide;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _guide ??= DefaultAssetBundle.of(context).loadString(Guide.asset, cache: false).then(Guide.parse);
  }

  @override
  Widget build(BuildContext context) => FutureBuilder(
    future: _guide,
    builder: (context, snapshot) {
      if (snapshot.hasError) return const Center(child: Text(Strings.userGuideMissing));
      final guide = snapshot.data;
      if (guide == null) return const Center(child: CircularProgressIndicator());
      return SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (final block in guide.intro) _Block(block),
            for (final section in guide.sections)
              Card(
                clipBehavior: Clip.antiAlias,
                child: ExpansionTile(
                  title: Text(section.title),
                  childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
                  expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [for (final block in section.blocks) _Block(block)],
                ),
              ),
          ],
        ),
      );
    },
  );
}

class _Block extends StatelessWidget {
  const _Block(this.block);

  final GuideBlock block;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context).textTheme;
    final heading = block.kind == GuideBlockKind.heading;
    final text = Text.rich(
      TextSpan(
        children: [
          for (final part in block.text)
            TextSpan(
              text: part.text,
              style: part.bold ? const TextStyle(fontWeight: FontWeight.w600) : null,
            ),
        ],
      ),
      style: heading ? theme.titleSmall : theme.bodyMedium,
    );
    final mark = switch (block.kind) {
      GuideBlockKind.bullet => '•',
      GuideBlockKind.step => '${block.number}.',
      _ => null,
    };
    return Padding(
      padding: EdgeInsets.only(top: heading ? 12 : 0, bottom: 8),
      child: mark == null
          ? Semantics(header: heading, child: text)
          : Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(mark, style: theme.bodyMedium),
                const SizedBox(width: 8),
                Expanded(child: text),
              ],
            ),
    );
  }
}
