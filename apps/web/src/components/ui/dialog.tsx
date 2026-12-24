"use client";

import { X } from "lucide-react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { cn } from "@/lib/cn";

/**
 * A modal built on the browser's own dialog element, which traps focus, closes on Escape
 * and returns focus to where it was. On phones it rises from the bottom as a sheet.
 */
export function Dialog({
  open,
  onClose,
  title,
  children,
  tone = "neutral",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ReactNode;
  tone?: "neutral" | "danger";
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={onClose}
      className={cn(
        "m-0 mt-auto w-full max-w-none rounded-t-2xl border border-line bg-raised p-0 text-fg shadow-pop",
        "backdrop:bg-black/50 sm:m-auto sm:max-w-lg sm:rounded-2xl",
        tone === "danger" && "border-t-4 border-t-negative-solid",
      )}
    >
      {open ? (
        <>
          <header className="flex items-center justify-between gap-4 border-b border-line px-5 py-4">
            <h2 id={titleId} className="text-base font-semibold">
              {title}
            </h2>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close"
              className="grid size-11 place-items-center rounded-lg hover:bg-muted sm:size-8"
            >
              <X aria-hidden="true" className="size-4" />
            </button>
          </header>
          <div className="max-h-[75dvh] overflow-y-auto px-5 pt-4 pb-[calc(1rem+env(safe-area-inset-bottom))] sm:pb-4">{children}</div>
        </>
      ) : null}
    </dialog>
  );
}
