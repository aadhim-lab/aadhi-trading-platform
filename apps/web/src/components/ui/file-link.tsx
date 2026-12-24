"use client";

import { Download } from "lucide-react";
import { useRef, useState, type MouseEvent, type ReactNode } from "react";
import { buttonClass } from "./button";

type Step = "idle" | "fetching" | "ready" | "failed" | "unsupported";

const MESSAGE: Partial<Record<Step, string>> = {
  fetching: "Fetching the file…",
  ready: "The file is ready. Tap again to save or share it.",
  failed: "The file could not be fetched. Try again.",
  unsupported: "This device cannot save the file from here. Open this website in Safari to download it.",
};

/**
 * A link that saves a file.
 *
 * On an iPhone, a page opened from the home screen has no back button, and following a download
 * link there leaves the person on a preview they can only leave by closing the app
 * (https://bugs.webkit.org/show_bug.cgi?id=290847). There, the file goes to the share sheet
 * instead, which offers "Save to Files" and closes again. Everywhere else it is a plain download.
 */
export function FileLink({ href, name, label, children }: { href: string; name: string; label?: string; children: ReactNode }) {
  const [step, setStep] = useState<Step>("idle");
  const held = useRef<{ href: string; file: File } | null>(null);
  const busy = useRef(false);

  async function share() {
    if (busy.current) return;
    busy.current = true;
    try {
      let file = held.current?.href === href ? held.current.file : null;
      if (!file) {
        setStep("fetching");
        file = await fetchFile(href, name);
        held.current = { href, file };
      }
      const shareable = asShareable(file);
      if (!shareable) {
        setStep("unsupported");
        return;
      }
      await navigator.share({ files: [shareable] });
      held.current = null;
      setStep("idle");
    } catch (error) {
      const reason = error instanceof Error || error instanceof DOMException ? error.name : "";
      if (reason === "AbortError") {
        // The person closed the share sheet.
        held.current = null;
        setStep("idle");
      } else if (reason === "NotAllowedError") {
        // Fetching took longer than the browser lets a tap count for, so it wants a new one.
        setStep("ready");
      } else {
        held.current = null;
        setStep("failed");
      }
    } finally {
      busy.current = false;
    }
  }

  function onClick(event: MouseEvent) {
    if (!openedFromHomeScreen()) return;
    event.preventDefault();
    void share();
  }

  return (
    <span className="inline-flex max-w-full flex-col items-start gap-1">
      <a href={href} download={name} aria-label={label} onClick={onClick} className={buttonClass("secondary", "sm")}>
        <Download aria-hidden="true" className="size-4" />
        {children}
      </a>
      <span role="status" className="text-left text-xs text-fg-muted">
        {MESSAGE[step]}
      </span>
    </span>
  );
}

/** Only Apple's browser has this property, and only a page opened from the home screen has it true. */
function openedFromHomeScreen(): boolean {
  return (navigator as Navigator & { standalone?: boolean }).standalone === true;
}

async function fetchFile(href: string, name: string): Promise<File> {
  const response = await fetch(href);
  if (!response.ok) throw new Error(`The file answered ${response.status}`);
  const content = await response.blob();
  return new File([content], name, { type: content.type });
}

/** The file as the device will take it. Some types, such as JSON, may only be taken as text; the content stays the same. */
function asShareable(file: File): File | null {
  if (typeof navigator.canShare !== "function") return null;
  const candidates = [file, new File([file], file.name, { type: "text/plain" })];
  return candidates.find((candidate) => navigator.canShare({ files: [candidate] })) ?? null;
}
