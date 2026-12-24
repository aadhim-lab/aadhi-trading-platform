"use client";

import { unwrap } from "@aadhi/contracts";
import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useId, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { CheckboxField, TextField } from "@/components/ui/field";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { ApiProvider, isProblem, useApi } from "@/lib/api";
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
  const noticeId = useId();
  // The version that was on screen when the box was ticked, so agreeing never carries over to another text.
  const [agreedTo, setAgreedTo] = useState<number | null>(null);
  const notice = useQuery({
    queryKey: ["invitation-notice"] as const,
    // The text does not change under someone who is reading it. It is read again only when the server says it changed.
    staleTime: Infinity,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/auth/invitations/notice", { signal })),
  });
  const shown = notice.isSuccess && !notice.isFetching ? notice.data : null;
  const agreed = shown !== null && agreedTo === shown.version;
  const accept = useMutation({
    mutationFn: async (noticeVersion: number) =>
      unwrap(
        await api.POST("/v1/auth/invitations/accept", {
          body: { invitation_token: code, display_name: name.trim(), password, notice_version: noticeVersion },
        }),
      ),
    onError: (error) => {
      if (!isNoticeChanged(error)) return;
      setAgreedTo(null);
      void notice.refetch();
    },
  });

  const noticeChanged = isNoticeChanged(accept.error);
  // Any other conflict, such as an account that exists already. The server's own words say what to do.
  const conflict = !noticeChanged && isProblem(accept.error) && accept.error.status === 409 ? accept.error.problem.detail : undefined;

  const tooShort = password !== "" && password.length < MIN_PASSWORD;
  const mismatch = again !== "" && again !== password;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (tooShort || mismatch || !shown || !agreed) return;
    accept.mutate(shown.version);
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
      {notice.isFetching ? (
        <Loading label="Loading the notice" />
      ) : shown ? (
        <section aria-labelledby={noticeId} className="space-y-3 rounded-lg border border-line p-4">
          <h2 id={noticeId} className="text-sm font-semibold">
            {shown.title}
          </h2>
          <ul className="list-disc space-y-2 pl-5 text-sm">
            {shown.points.map((point) => (
              <li key={point}>{point}</li>
            ))}
          </ul>
          <CheckboxField
            label="I have read this and agree"
            name="agree"
            required
            checked={agreed}
            onChange={(event) => setAgreedTo(event.target.checked ? shown.version : null)}
          />
        </section>
      ) : (
        <Failure error={notice.error} onRetry={() => void notice.refetch()} what="the notice you need to agree to" />
      )}
      {noticeChanged ? (
        <p role="alert" className="rounded-lg bg-warning-soft px-3 py-2 text-sm font-medium text-warning">
          The notice has changed since you opened this page. Read it again, then tick the box to agree.
        </p>
      ) : conflict ? (
        <p role="alert" className="rounded-lg bg-negative-soft px-3 py-2 text-sm font-medium text-negative">
          {conflict}{" "}
          <Link href="/sign-in" className="underline underline-offset-4">
            {copy.signIn}
          </Link>
        </p>
      ) : (
        <FormError error={accept.error} />
      )}
      {accept.isError && !noticeChanged && !conflict ? (
        <p className="text-sm text-fg-muted">
          If part of the code was missing when you copied it, the code is refused too.{" "}
          <button type="button" onClick={onAnotherCode} className="font-medium text-accent-text underline underline-offset-4">
            Paste the link or code again
          </button>
        </p>
      ) : null}
      <Button type="submit" variant="primary" size="lg" busy={accept.isPending} disabled={!agreed} className="w-full">
        Create my account
      </Button>
    </form>
  );
}

function isNoticeChanged(error: unknown): boolean {
  return isProblem(error) && error.status === 409 && (error.problem.reason_codes?.includes("NOTICE_CHANGED") ?? false);
}
