"use client";

import { unwrap } from "@aadhi/contracts";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";
import { ApiProvider, useApi } from "@/lib/api";
import { copy } from "@/lib/copy";

const MIN_PASSWORD = 12;

export function AcceptInvitationScreen({ token }: { token: string | undefined }) {
  return (
    <ApiProvider>
      <AcceptInvitationForm token={token} />
    </ApiProvider>
  );
}

export function AcceptInvitationForm({ token }: { token: string | undefined }) {
  const api = useApi();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const accept = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/v1/auth/invitations/accept", {
          body: { invitation_token: token ?? "", display_name: name.trim(), password },
        }),
      ),
  });

  const tooShort = password !== "" && password.length < MIN_PASSWORD;
  const mismatch = again !== "" && again !== password;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (tooShort || mismatch) return;
    accept.mutate();
  }

  if (!token) {
    return (
      <p role="alert" className="text-sm text-negative">
        This link is incomplete. Open the link from your invitation email again.
      </p>
    );
  }

  if (accept.isSuccess) {
    return (
      <div className="space-y-4">
        <p role="status" className="text-sm">
          Your account is ready, {accept.data.display_name}. Sign in to set up two-step sign-in.
        </p>
        <Link
          href="/sign-in"
          className="inline-flex min-h-12 w-full items-center justify-center rounded-lg bg-accent px-5 font-medium text-on-accent hover:bg-accent-hover"
        >
          {copy.signIn}
        </Link>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <TextField label="Your name" name="name" autoComplete="name" required maxLength={80} value={name} onChange={(event) => setName(event.target.value)} />
      <TextField
        label="Choose a password"
        hint={`At least ${MIN_PASSWORD} characters. A few unrelated words work well.`}
        type="password"
        name="new-password"
        autoComplete="new-password"
        required
        minLength={MIN_PASSWORD}
        maxLength={128}
        value={password}
        error={tooShort ? `Use at least ${MIN_PASSWORD} characters.` : undefined}
        onChange={(event) => setPassword(event.target.value)}
      />
      <TextField
        label="Type the password again"
        type="password"
        name="new-password-again"
        autoComplete="new-password"
        required
        value={again}
        error={mismatch ? "The two passwords do not match." : undefined}
        onChange={(event) => setAgain(event.target.value)}
      />
      <FormError error={accept.error} />
      <Button type="submit" variant="primary" size="lg" busy={accept.isPending} className="w-full">
        Create my account
      </Button>
    </form>
  );
}
