"use client";

import { useState } from "react";
import { FormError, Loading } from "@/components/ui/states";
import { useStrategyVersion } from "@/lib/queries";

function Code({ text }: { text: string }) {
  return (
    // Focusable, so that a long line can be scrolled to with the keyboard.
    <pre tabIndex={0} role="region" aria-label="The rules as code" className="mt-2 max-h-96 overflow-auto rounded-lg border border-line p-3 text-xs">
      <code>{text}</code>
    </pre>
  );
}

/** A strategy written out as code, for a person who reads code. It is text to read; nothing runs it. */
export function StrategyCode({ code }: { code: string | null | undefined }) {
  if (!code) return null;
  return (
    <details>
      <summary className="cursor-pointer text-sm font-medium">Show the rules as code</summary>
      <Code text={code} />
    </details>
  );
}

/** The same for a saved version, read when it is opened. */
export function VersionCode({ versionId }: { versionId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium">Show the rules as code</summary>
      {open ? <Loaded versionId={versionId} /> : null}
    </details>
  );
}

function Loaded({ versionId }: { versionId: string }) {
  const detail = useStrategyVersion(versionId);
  if (detail.error) return <FormError error={detail.error} />;
  if (!detail.data) return <Loading />;
  return <Code text={detail.data.code ?? "This version has no code view."} />;
}
