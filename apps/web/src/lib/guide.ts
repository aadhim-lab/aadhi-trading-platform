/**
 * Reads docs/user-guide.md. It uses a small part of Markdown on purpose, so that the web and the
 * phone show it alike: headings, paragraphs, flat lists and bold. Anything else is an error, which
 * the tests find before a reader does. apps/mobile/lib/src/guide.dart follows the same rules.
 */
export interface TextPart {
  text: string;
  bold: boolean;
}

interface GuideList {
  kind: "bullets" | "steps";
  items: TextPart[][];
}

export type GuideBlock = { kind: "heading" | "paragraph"; text: TextPart[] } | GuideList;

export interface GuideSection {
  id: string;
  title: string;
  blocks: GuideBlock[];
}

export interface Guide {
  title: string;
  intro: GuideBlock[];
  sections: GuideSection[];
}

const UNSUPPORTED = /^(#{4,}|>|\||```|\s|\* |\+ |!\[)|\]\(|`|<|_{2}/;

export function parseGuide(markdown: string): Guide {
  const guide: Guide = { title: "", intro: [], sections: [] };
  let list: GuideList | undefined;
  for (const line of markdown.split("\n")) {
    if (line === "") {
      list = undefined;
      continue;
    }
    if (UNSUPPORTED.test(line)) throw new Error(`The user guide uses Markdown the apps do not show: ${line}`);
    const blocks = guide.sections.at(-1)?.blocks ?? guide.intro;
    const item = /^(-|\d+\.) (.+)$/.exec(line);
    if (item) {
      const kind = item[1] === "-" ? "bullets" : "steps";
      if (list?.kind !== kind) {
        list = { kind, items: [] };
        blocks.push(list);
      }
      list.items.push(parts(item[2]!));
      continue;
    }
    list = undefined;
    if (line.startsWith("# ")) guide.title = line.slice(2);
    else if (line.startsWith("## ")) guide.sections.push({ id: slug(line.slice(3)), title: line.slice(3), blocks: [] });
    else if (line.startsWith("### ")) blocks.push({ kind: "heading", text: parts(line.slice(4)) });
    else blocks.push({ kind: "paragraph", text: parts(line) });
  }
  return guide;
}

function parts(line: string): TextPart[] {
  const pieces = line.split("**");
  if (pieces.length % 2 === 0) throw new Error(`Bold text is not closed in the user guide: ${line}`);
  return pieces.map((text, at) => ({ text, bold: at % 2 === 1 })).filter((part) => part.text !== "");
}

/** The same anchor that GitHub gives a heading. */
function slug(title: string): string {
  return title.toLowerCase().replaceAll(/[^a-z0-9 -]/g, "").replaceAll(" ", "-");
}
