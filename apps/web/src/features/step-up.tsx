"use client";

import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/field";
import { isProblem } from "@/lib/api";
import { useStepUp } from "@/lib/queries";

/** True when the server refused a change until a fresh authenticator code is confirmed. */
export function needsStepUp(error: unknown): boolean {
  return isProblem(error, "MFA_REQUIRED");
}

/**
 * Asks for a fresh authenticator code, confirms it with the server, then calls `onConfirmed`
 * so the refused change is sent again with its original idempotency key.
 */
export function StepUpPrompt({ onConfirmed }: { onConfirmed: () => void }) {
  const [code, setCode] = useState("");
  const stepUp = useStepUp();

  function submit(event: FormEvent) {
    event.preventDefault();
    event.stopPropagation();
    stepUp.mutate(code, {
      onSuccess: onConfirmed,
      onSettled: () => setCode(""),
    });
  }

  return (
    <form onSubmit={submit} className="space-y-3 rounded-lg bg-warning-soft p-3">
      <p className="text-sm font-medium">Confirm it is you. This change needs a fresh code from your authenticator app.</p>
      <TextField
        label="Six-digit code"
        name="step-up-code"
        inputMode="numeric"
        autoComplete="one-time-code"
        pattern="[0-9]{6}"
        maxLength={6}
        required
        value={code}
        error={stepUp.isError ? "That code was not accepted. Wait for the next one and try again." : undefined}
        onChange={(event) => setCode(event.target.value.replaceAll(/\D/g, ""))}
      />
      <Button type="submit" variant="primary" busy={stepUp.isPending} disabled={code.length !== 6}>
        Confirm and continue
      </Button>
    </form>
  );
}
