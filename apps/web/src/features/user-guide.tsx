import { Card } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page";
import guideFile from "@/content/user-guide.json";
import { copy } from "@/lib/copy";
import { parseGuide, type GuideBlock, type TextPart } from "@/lib/guide";

const guide = parseGuide(guideFile.markdown);

/** docs/user-guide.md, the same text as on the phone and on GitHub. */
export function UserGuideScreen() {
  return (
    <>
      <PageHeader title={copy.userGuide} />
      <div className="max-w-3xl space-y-4">
        <div className="space-y-3 leading-relaxed">
          <Blocks blocks={guide.intro} />
        </div>
        <nav aria-label="In this guide">
          <Card title="In this guide">
            <ul className="grid gap-x-6 sm:grid-cols-2">
              {guide.sections.map((section) => (
                <li key={section.id}>
                  <a href={`#${section.id}`} className="flex min-h-11 items-center text-sm font-medium text-accent-text hover:underline sm:min-h-9">
                    {section.title}
                  </a>
                </li>
              ))}
            </ul>
          </Card>
        </nav>
        {guide.sections.map((section) => (
          <section key={section.id} id={section.id} aria-labelledby={`${section.id}-title`} className="scroll-mt-32 space-y-3 pt-4 leading-relaxed">
            <h2 id={`${section.id}-title`} className="text-lg font-semibold tracking-tight">
              {section.title}
            </h2>
            <Blocks blocks={section.blocks} />
          </section>
        ))}
      </div>
    </>
  );
}

function Blocks({ blocks }: { blocks: readonly GuideBlock[] }) {
  return blocks.map((block, at) => {
    switch (block.kind) {
      case "heading":
        return (
          <h3 key={at} className="pt-2 font-semibold">
            <Words text={block.text} />
          </h3>
        );
      case "paragraph":
        return (
          <p key={at}>
            <Words text={block.text} />
          </p>
        );
      default: {
        const List = block.kind === "steps" ? "ol" : "ul";
        return (
          <List key={at} className={block.kind === "steps" ? "list-decimal space-y-2 pl-6" : "list-disc space-y-2 pl-6"}>
            {block.items.map((item, index) => (
              <li key={index}>
                <Words text={item} />
              </li>
            ))}
          </List>
        );
      }
    }
  });
}

function Words({ text }: { text: readonly TextPart[] }) {
  return text.map((part, at) => (part.bold ? <strong key={at} className="font-semibold">{part.text}</strong> : part.text));
}
