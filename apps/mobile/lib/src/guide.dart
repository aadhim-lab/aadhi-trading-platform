/// Reads docs/user-guide.md, copied into the app by `tool/sync_brand.dart`.
///
/// It uses a small part of Markdown on purpose, so that the phone and the web show it alike:
/// headings, paragraphs, flat lists and bold. Anything else is an error, which the tests find
/// before a reader does. `apps/web/src/lib/guide.ts` follows the same rules.
library;

typedef TextPart = ({String text, bool bold});

enum GuideBlockKind { heading, paragraph, bullet, step }

class GuideBlock {
  const GuideBlock(this.kind, this.text, {this.number});

  final GuideBlockKind kind;
  final List<TextPart> text;

  /// The number of a step.
  final int? number;
}

class GuideSection {
  GuideSection(this.title);

  final String title;
  final List<GuideBlock> blocks = [];
}

class Guide {
  Guide._(this.intro, this.sections);

  factory Guide.parse(String markdown) {
    final intro = <GuideBlock>[];
    final sections = <GuideSection>[];
    for (final line in markdown.split('\n')) {
      if (line.isEmpty || line.startsWith('# ')) continue;
      if (_unsupported.hasMatch(line)) {
        throw FormatException('The user guide uses Markdown the apps do not show', line);
      }
      if (line.startsWith('## ')) {
        sections.add(GuideSection(line.substring(3)));
        continue;
      }
      final blocks = sections.isEmpty ? intro : sections.last.blocks;
      final step = _step.firstMatch(line);
      blocks.add(switch (line) {
        _ when line.startsWith('### ') => GuideBlock(GuideBlockKind.heading, _parts(line.substring(4))),
        _ when line.startsWith('- ') => GuideBlock(GuideBlockKind.bullet, _parts(line.substring(2))),
        _ when step != null => GuideBlock(GuideBlockKind.step, _parts(step[2]!), number: int.parse(step[1]!)),
        _ => GuideBlock(GuideBlockKind.paragraph, _parts(line)),
      });
    }
    return Guide._(intro, sections);
  }

  static const asset = 'assets/guide/user-guide.md';
  static final _unsupported = RegExp(r'^(#{4,}|>|\||```|\s|\* |\+ |!\[)|\]\(|`|<|_{2}');
  static final _step = RegExp(r'^(\d+)\. (.+)$');

  final List<GuideBlock> intro;
  final List<GuideSection> sections;

  static List<TextPart> _parts(String line) {
    final pieces = line.split('**');
    if (pieces.length.isEven) throw FormatException('Bold text is not closed in the user guide', line);
    return [
      for (final (at, text) in pieces.indexed)
        if (text.isNotEmpty) (text: text, bold: at.isOdd),
    ];
  }
}
