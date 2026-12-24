"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { TextAreaField, TextField } from "@/components/ui/field";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useJournalNotes, useMe, useSaveNote, type NoteChange } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Note = Schemas["JournalNote"];
/** What a note is about, besides its account. */
export interface NoteSubject {
  order_id: string;
  instrument_id: string;
}

const TAG = /^[a-z0-9][a-z0-9_-]{0,23}$/;
const MAX_TAGS = 10;
const MAX_TEXT = 2000;

/** "Breakout, late entry" as the tags "breakout" and "late-entry". */
export function readTags(typed: string): string[] {
  const words = typed.split(",").map((part) => part.trim().toLowerCase().replaceAll(/\s+/g, "-"));
  return [...new Set(words.filter((word) => word !== ""))];
}

function tagError(tags: readonly string[]): string | undefined {
  if (tags.length > MAX_TAGS) return `At most ${MAX_TAGS} tags.`;
  const wrong = tags.find((tag) => !TAG.test(tag));
  return wrong ? `“${wrong}” cannot be a tag. Use up to 24 letters, digits, hyphens or underscores.` : undefined;
}

/** The person's own notes on an account. */
export function JournalCard({ accountId }: { accountId: string }) {
  const [tag, setTag] = useState("");
  const [writing, setWriting] = useState(false);
  return (
    <Card
      title="Journal"
      aside={
        writing ? null : (
          <Button size="sm" onClick={() => setWriting(true)}>
            Write a note
          </Button>
        )
      }
    >
      {writing ? <NoteForm accountId={accountId} onDone={() => setWriting(false)} /> : null}
      {tag ? (
        <p className="mb-3 flex flex-wrap items-center gap-2 text-sm">
          Notes tagged <span className="font-semibold">{tag}</span>
          <Button size="sm" variant="ghost" onClick={() => setTag("")}>
            Show all
          </Button>
        </p>
      ) : null}
      <NoteList accountId={accountId} tag={tag} onTag={setTag} />
    </Card>
  );
}

/** Notes on one order, inside its details. */
export function OrderNotes({ accountId, subject }: { accountId: string; subject: NoteSubject }) {
  const [writing, setWriting] = useState(false);
  return (
    <section aria-label="Your notes" className="space-y-2 border-t border-line pt-3">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold">Notes</h3>
        {writing ? null : (
          <Button size="sm" onClick={() => setWriting(true)}>
            Write a note
          </Button>
        )}
      </div>
      {writing ? <NoteForm accountId={accountId} subject={subject} onDone={() => setWriting(false)} /> : null}
      <NoteList accountId={accountId} orderId={subject.order_id} />
    </section>
  );
}

function NoteList({ accountId, orderId = "", tag = "", onTag }: { accountId: string; orderId?: string; tag?: string; onTag?: (tag: string) => void }) {
  const notes = useJournalNotes(accountId, { orderId, tag });
  const me = useMe();
  const rows = notes.data?.pages.flatMap((page) => page.items) ?? [];
  if (notes.isPending) return <Loading rows={2} label="Loading notes" />;
  if (notes.isError) return <Failure error={notes.error} onRetry={() => void notes.refetch()} what="notes" />;
  if (rows.length === 0) {
    if (orderId) return <p className="text-sm text-fg-muted">No notes on this order.</p>;
    return <Empty title="No notes yet">Write down why you traded and what you learned. Everyone with access to this account can read it.</Empty>;
  }
  return (
    <>
      <ul aria-label="Notes" className="divide-y divide-line">
        {rows.map((note) => (
          <NoteRow key={note.note_id} note={note} mine={note.author_id === me.data?.user.user_id} onTag={onTag} />
        ))}
      </ul>
      {notes.hasNextPage ? (
        <div className="mt-3 flex justify-center">
          <Button size="sm" busy={notes.isFetchingNextPage} onClick={() => void notes.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </>
  );
}

function NoteRow({ note, mine, onTag }: { note: Note; mine: boolean; onTag?: ((tag: string) => void) | undefined }) {
  const [mode, setMode] = useState<"view" | "change" | "remove">("view");
  const remove = useSaveNote();
  const { keyFor } = useIdempotencyKey();
  if (mode === "change") {
    return (
      <li className="py-3">
        <NoteForm accountId={note.account_id} note={note} onDone={() => setMode("view")} />
      </li>
    );
  }
  const change: NoteChange = { kind: "remove", noteId: note.note_id, version: note.version };
  return (
    <li className="space-y-2 py-3 text-sm">
      <p className="break-words whitespace-pre-wrap">{note.text}</p>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted">
        <span className="num">{formatDateTime(note.created_at)}</span>
        {note.version > 1 ? <span>changed</span> : null}
        {mine ? null : <span>by someone else</span>}
        {note.instrument_id ? <InstrumentName id={note.instrument_id} /> : null}
        {note.order_id && onTag ? (
          <Link href={`/trade?order=${note.order_id}`} className="text-accent-text hover:underline">
            See the order
          </Link>
        ) : null}
        {note.simulated ? <SimulatedBadge /> : null}
      </div>
      {note.tags.length > 0 ? (
        <ul aria-label="Tags" className="flex flex-wrap gap-1.5">
          {note.tags.map((tag) => (
            <li key={tag}>
              {onTag ? (
                <Button size="sm" variant="ghost" aria-label={`Show notes tagged ${tag}`} onClick={() => onTag(tag)}>
                  #{tag}
                </Button>
              ) : (
                <span className="text-xs text-fg-muted">#{tag}</span>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      <FormError error={remove.error} />
      {mine && mode === "view" ? (
        <div className="flex gap-2">
          <Button size="sm" onClick={() => setMode("change")}>
            Change
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setMode("remove")}>
            Remove
          </Button>
        </div>
      ) : null}
      {mode === "remove" ? (
        <div className="flex flex-wrap items-center gap-2">
          <span>Remove this note?</span>
          <Button size="sm" variant="danger" busy={remove.isPending} onClick={() => remove.mutate({ change, key: keyFor(change) })}>
            Remove note
          </Button>
          <Button size="sm" onClick={() => setMode("view")}>
            Keep it
          </Button>
        </div>
      ) : null}
    </li>
  );
}

function NoteForm({ accountId, subject, note, onDone }: { accountId: string; subject?: NoteSubject; note?: Note; onDone: () => void }) {
  const [text, setText] = useState(note?.text ?? "");
  const [typed, setTyped] = useState(note?.tags.join(", ") ?? "");
  const save = useSaveNote();
  const { keyFor } = useIdempotencyKey();
  const tags = readTags(typed);
  const wrong = tagError(tags);
  const ready = text.trim() !== "" && !wrong;

  function submit(event: FormEvent) {
    event.preventDefault();
    // Inside an order's details this form must not submit anything around it.
    event.stopPropagation();
    if (!ready) return;
    const change: NoteChange = note
      ? { kind: "change", noteId: note.note_id, version: note.version, body: { text: text.trim(), tags } }
      : { kind: "write", body: { account_id: accountId, ...subject, text: text.trim(), tags } };
    save.mutate({ change, key: keyFor(change) }, { onSuccess: onDone });
  }

  return (
    <form onSubmit={submit} noValidate className="mb-4 space-y-3">
      <TextAreaField label="Note" maxLength={MAX_TEXT} value={text} onChange={(event) => setText(event.target.value)} />
      <TextField label="Tags (optional)" hint="Separate them with commas, for example: breakout, late entry." value={typed} error={wrong} onChange={(event) => setTyped(event.target.value)} />
      <FormError error={save.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" busy={save.isPending} disabled={!ready}>
          Save note
        </Button>
      </div>
    </form>
  );
}
