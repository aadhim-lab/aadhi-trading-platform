"use client";

import type { Schemas } from "@aadhi/contracts";
import { Card } from "@/components/ui/card";
import { Failure } from "@/components/ui/states";
import { formatDateTime } from "@/lib/format";
import { useNews } from "@/lib/queries";

/** Only a web address becomes a link. Anything else a third party sends stays text. */
function webAddress(url: string): string | null {
  try {
    const { protocol, href } = new URL(url);
    return protocol === "https:" || protocol === "http:" ? href : null;
  } catch {
    return null;
  }
}

/** Headlines by others, with the source they came from. Nothing at all while there is no source. */
export function NewsCard({ instrument }: { instrument: Schemas["Instrument"] }) {
  // Nobody writes about a simulated instrument, so nothing is asked.
  const news = useNews(instrument.data_source === "SYNTHETIC" ? null : instrument.instrument_id);
  if (news.isError) {
    return (
      <Card title="Headlines">
        <Failure error={news.error} onRetry={() => void news.refetch()} what="headlines" />
      </Card>
    );
  }
  const data = news.data;
  // A headline without its source may not be shown.
  if (!data?.available || !data.source) return null;
  const sourceUrl = webAddress(data.source.url);
  return (
    <Card title="Headlines" aside={data.as_of ? <span>Read <span className="num">{formatDateTime(data.as_of)}</span></span> : null}>
      {data.items.length === 0 ? (
        <p className="text-sm">No recent headlines were found.</p>
      ) : (
        <ul aria-label="Headlines" className="divide-y divide-line">
          {data.items.map((item) => {
            const href = webAddress(item.url);
            return (
              <li key={item.url} className="py-2.5 text-sm first:pt-0 last:pb-0">
                {href ? (
                  <a href={href} target="_blank" rel="noopener noreferrer" className="font-medium break-words text-accent-text hover:underline">
                    {item.title}
                    <span className="sr-only"> (opens the publisher&apos;s site)</span>
                  </a>
                ) : (
                  <span className="font-medium break-words">{item.title}</span>
                )}
                <p className="text-xs text-fg-muted">
                  {item.publisher}, <span className="num">{formatDateTime(item.seen_at)}</span>
                </p>
              </li>
            );
          })}
        </ul>
      )}
      <p className="mt-3 border-t border-line pt-3 text-xs text-fg-muted">
        {sourceUrl ? (
          <a href={sourceUrl} target="_blank" rel="noopener noreferrer" className="underline">
            {data.source.attribution}
          </a>
        ) : (
          data.source.attribution
        )}{" "}
        The headlines are the publishers&apos; words. They are not checked here and are not advice.
      </p>
    </Card>
  );
}
