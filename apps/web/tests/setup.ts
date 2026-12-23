import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

afterEach(() => cleanup());

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn(), prefetch: vi.fn() }),
}));

// jsdom does not open modal dialogs; this is the part of the behaviour the screens rely on.
if (typeof HTMLDialogElement !== "undefined") {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
}

// The test runner cannot pass a jsdom file through a Request (it fails reading the bytes with
// this jsdom version), so uploads use the runtime's own Request, FormData, File and Blob.
if (typeof window !== "undefined") {
  const RuntimeRequest: unknown = Object.getPrototypeOf(globalThis.Request);
  const runtimeForm = await new Response("", { headers: { "content-type": "application/x-www-form-urlencoded" } }).formData();
  const { Blob: RuntimeBlob, File: RuntimeFile } = await import("node:buffer");
  Object.assign(globalThis, { Request: RuntimeRequest, FormData: runtimeForm.constructor, Blob: RuntimeBlob, File: RuntimeFile });
}
