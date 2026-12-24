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
import { invitationCode } from "@/lib/invitation";

const MIN_PASSWORD = 12;

export function AcceptInvitationScreen({ token }: { token: string | undefined }) {
  return (
    <ApiProvider>
      <AcceptInvitationForm token={token} />
    </ApiProvider>
  );
}

export function AcceptInvitationForm({ token }: { token: string | undefined }) {
  const [code, setCode] = useState(() => invitationCode(token ?? ""));
  return code ? <DetailsForm code={code} onAnotherCode={() => setCode("")} /> : <CodeForm onCode={setCode} />;
}

/** For a link that lost its code, and for the first person, whose code is printed by the server without a link. */
function CodeForm({ onCode }: { onCode: (code: string) => void }) {
  const [text, setText] = useState("");
  const [empty, setEmpty] = useState(false);

  function submit(event: FormEvent) {
    event.preventDefault();
    const code = invitationCode(text);
    setEmpty(!code);
    if (code) onCode(code);
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <p role="status" className="text-sm">
        This link is cut short: the long code at its end is missing. Copy the whole link, including the code, and open it again, or paste
        it here.
      </p>
      <TextField
        label="Invitation link or code"
        hint="Spaces and line breaks in it do no harm."
        name="invitation"
        autoComplete="off"
        autoCapitalize="none"
        autoCorrect="off"
        spellCheck={false}
        required
        value={text}
        error={empty ? "There is no code in this. Copy the whole link, including the long code at the end." : undefined}
        onChange={(event) => {
          setText(event.target.value);
          setEmpty(false);
        }}
      />
      <Button type="submit" variant="primary" size="lg" className="w-full">
        Continue
      </Button>
    </form>
  );
}

function DetailsForm({ code, onAnotherCode }: { code: string; onAnotherCode: () => void }) {
  const api = useApi();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const accept = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/v1/auth/invitations/accept", {
          body: { invitation_token: code, display_name: name.trim(), password },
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
      {accept.isError ? (
        <p className="text-sm text-fg-muted">
          If part of the code was missing when you copied it, the code is refused too.{" "}
          <button type="button" onClick={onAnotherCode} className="font-medium text-accent-text underline underline-offset-4">
            Paste the link or code again
          </button>
        </p>
      ) : null}
      <Button type="submit" variant="primary" size="lg" busy={accept.isPending} className="w-full">
        Create my account
      </Button>
    </form>
  );
}
