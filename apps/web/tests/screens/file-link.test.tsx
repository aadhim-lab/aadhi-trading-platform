import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileLink } from "@/components/ui/file-link";

const HREF = "/api/v1/reports/rpt_1/content";
const share = vi.fn<(data: ShareData) => Promise<void>>();
const canShare = vi.fn<(data: ShareData) => boolean>();
const fetched = vi.fn<(href: string) => Promise<Response>>();

function fromHomeScreen(value: boolean) {
  Object.defineProperty(navigator, "standalone", { value, configurable: true });
}

function show(name = "trades.csv") {
  render(
    <FileLink href={HREF} name={name} label="Download Trades">
      CSV
    </FileLink>,
  );
  return screen.getByRole("link", { name: "Download Trades" });
}

describe("saving a file (V3-04.05)", () => {
  beforeEach(() => {
    share.mockReset().mockResolvedValue(undefined);
    canShare.mockReset().mockReturnValue(true);
    fetched.mockReset().mockImplementation(async () => new Response("a,b\n1,2\n", { headers: { "content-type": "text/csv" } }));
    Object.defineProperty(navigator, "share", { value: share, configurable: true });
    Object.defineProperty(navigator, "canShare", { value: canShare, configurable: true });
    vi.stubGlobal("fetch", fetched);
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    for (const name of ["standalone", "share", "canShare"]) Reflect.deleteProperty(navigator, name);
  });

  it("is a plain download in a browser", async () => {
    const link = show();
    expect(link).toHaveAttribute("href", HREF);
    expect(link).toHaveAttribute("download", "trades.csv");
    const followed = new MouseEvent("click", { bubbles: true, cancelable: true });
    // Stops the test page from navigating, after the link has had its say.
    let prevented = true;
    window.addEventListener("click", (event) => { prevented = event.defaultPrevented; event.preventDefault(); }, { once: true });
    link.dispatchEvent(followed);
    expect(prevented).toBe(false);
    expect(fetched).not.toHaveBeenCalled();
  });

  it("offers the share sheet instead of leaving the page, when opened from a home screen", async () => {
    fromHomeScreen(true);
    await userEvent.click(show());
    await waitFor(() => expect(share).toHaveBeenCalledTimes(1));
    expect(fetched).toHaveBeenCalledWith(HREF);
    const file = share.mock.calls[0]![0].files![0]!;
    expect(file.name).toBe("trades.csv");
    expect(await file.text()).toBe("a,b\n1,2\n");
    await waitFor(() => expect(screen.getByRole("status")).toBeEmptyDOMElement());
  });

  it("asks for a second tap when fetching took too long, and does not fetch again", async () => {
    fromHomeScreen(true);
    share.mockRejectedValueOnce(new DOMException("no activation", "NotAllowedError"));
    const link = show();
    await userEvent.click(link);
    expect(await screen.findByText("The file is ready. Tap again to save or share it.")).toBeInTheDocument();
    await userEvent.click(link);
    await waitFor(() => expect(share).toHaveBeenCalledTimes(2));
    expect(fetched).toHaveBeenCalledTimes(1);
  });

  it("sends a type the device refuses as text, with the same content", async () => {
    fromHomeScreen(true);
    canShare.mockImplementation((data) => data.files![0]!.type === "text/plain");
    await userEvent.click(show("record.json"));
    await waitFor(() => expect(share).toHaveBeenCalledTimes(1));
    const file = share.mock.calls[0]![0].files![0]!;
    expect(file.name).toBe("record.json");
    expect(await file.text()).toBe("a,b\n1,2\n");
  });

  it("says so when the file cannot be fetched or shared, and stays quiet when the sheet is closed", async () => {
    fromHomeScreen(true);
    const link = show();
    fetched.mockResolvedValueOnce(new Response("", { status: 404 }));
    await userEvent.click(link);
    expect(await screen.findByText("The file could not be fetched. Try again.")).toBeInTheDocument();
    canShare.mockReturnValue(false);
    await userEvent.click(link);
    expect(await screen.findByText(/Open this website in Safari/)).toBeInTheDocument();
    canShare.mockReturnValue(true);
    share.mockRejectedValueOnce(new DOMException("closed", "AbortError"));
    await userEvent.click(link);
    await waitFor(() => expect(screen.getByRole("status")).toBeEmptyDOMElement());
  });
});
