/**
 * Goes to a page once. After signing out, every request still under way is refused and asks for
 * the sign-in page too. Each new ask would cancel the one before it and start the load again.
 */
export function leaveOnce(go: () => void): () => void {
  let leaving = false;
  return () => {
    if (leaving) return;
    leaving = true;
    // The browser can bring this page back as it was, with the Back button. It must be able to leave again.
    window.addEventListener("pageshow", () => { leaving = false; }, { once: true });
    go();
  };
}
