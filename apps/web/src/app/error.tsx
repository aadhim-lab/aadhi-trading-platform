"use client";

import { Button } from "@/components/ui/button";

export default function ErrorPage({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col justify-center gap-3 px-4">
      <h1 className="text-xl font-semibold">This screen could not be shown</h1>
      <p className="text-sm text-fg-muted">
        Nothing was changed. Trading on the server is not affected by a problem in this page.
      </p>
      {error.digest ? <p className="num text-xs text-fg-muted">Reference {error.digest}</p> : null}
      <div>
        <Button variant="primary" onClick={reset}>
          Try again
        </Button>
      </div>
    </main>
  );
}
