"use client";

import { ApiProblemError, isProblem, type Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { CheckboxField, TextField } from "@/components/ui/field";
import { QrCode } from "@/components/ui/qr-code";
import { FormError } from "@/components/ui/states";
import { brand } from "@/lib/brand";
import { copy } from "@/lib/copy";
import type { EnrolmentDone, OrganizationStep, SignInStep } from "@/lib/server/auth";

type Step =
  | { name: "password" }
  | { name: "organization" }
  | { name: "returned" }
  | { name: "code"; recovery: boolean }
  | { name: "enrol"; enrolment: Schemas["TotpEnrolment"] }
  | { name: "recovery-codes"; codes: string[] };

/** Call one of this site's own /session routes. They set the cookies; the page sees no token. */
async function session<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/session/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
  if (response.ok) return (response.status === 204 ? undefined : await response.json()) as T;
  const problem: unknown = await response.json().catch(() => null);
  if (isProblem(problem)) throw new ApiProblemError(problem, response.status);
  throw new Error("unexpected response");
}

/** Only a path on this site may be the place to go after sign-in. */
export function safeNext(next: string | null | undefined): string {
  return next && /^\/(?!\/|\\)/.test(next) ? next : "/";
}

/** The person came back without an answer, for example because they stopped at their organization. */
class NothingReturned extends Error {}

/** The page to open after sign-in, kept in this tab while the person is at their organization. */
const NEXT_KEY = "aq-after-sign-in";

interface SignInProps {
  next?: string | undefined;
  /** The code of the person's organization, from the link their administrator gave them. */
  organization?: string | undefined;
  /** What the organization's identity provider sent back in the address, and whose address it is. */
  returned?: { provider_id: string; code: string; state: string } | undefined;
  go?: (path: string) => void;
}

export function SignInScreen({ next, organization, returned, go = (path) => window.location.assign(path) }: SignInProps) {
  const [step, setStep] = useState<Step>(
    returned ? { name: "returned" } : organization ? { name: "organization" } : { name: "password" },
  );
  const [organizationCode, setOrganizationCode] = useState(organization ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [saved, setSaved] = useState(false);

  const finish = () => {
    const kept = window.sessionStorage.getItem(NEXT_KEY);
    window.sessionStorage.removeItem(NEXT_KEY);
    go(safeNext(returned ? kept : next));
  };

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(caught);
      // The link between the two steps has expired: start again from the password.
      if (hasExpired(caught)) setStep({ name: "password" });
    } finally {
      setBusy(false);
      setCode("");
    }
  }

  function startAgain() {
    setCode("");
    setError(null);
    setStep({ name: "password" });
  }

  async function secondStep(result: SignInStep) {
    if (result.status === "MFA_ENROLMENT_REQUIRED") {
      setStep({ name: "enrol", enrolment: await session<Schemas["TotpEnrolment"]>("mfa/enrol") });
    } else {
      setStep({ name: "code", recovery: false });
    }
  }

  function submitOrganization(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const { authorization_url } = await session<OrganizationStep>("organization/start", {
        organization_code: organizationCode.trim(),
      });
      window.sessionStorage.setItem(NEXT_KEY, safeNext(next));
      go(authorization_url);
    });
  }

  const taken = useRef(false);
  useEffect(() => {
    if (!returned || taken.current) return;
    taken.current = true; // the code works once
    window.history.replaceState(null, "", window.location.pathname);
    void run(async () => {
      try {
        if (!returned.code || !returned.state) throw new NothingReturned("the organization sent no code");
        await secondStep(await session<SignInStep>("organization/finish", returned));
      } catch (caught) {
        setStep({ name: "organization" });
        throw caught;
      }
    });
    // Once, with what the address held when the page opened.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function submitPassword(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const result = await session<SignInStep>("sign-in", { email: email.trim(), password });
      setPassword("");
      await secondStep(result);
    });
  }

  function submitCode(event: FormEvent) {
    event.preventDefault();
    if (step.name !== "code") return;
    void run(async () => {
      await session<void>("mfa/verify", step.recovery ? { recovery_code: code.trim() } : { code: code.trim() });
      finish();
    });
  }

  function submitEnrolment(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      const done = await session<EnrolmentDone>("mfa/enrol/confirm", { code: code.trim() });
      setStep({ name: "recovery-codes", codes: done.recovery_codes });
    });
  }

  if (step.name === "returned") {
    return (
      <p role="status" className="text-sm text-fg-muted">
        Checking your organization&apos;s answer.
      </p>
    );
  }

  if (step.name === "organization") {
    return (
      <form onSubmit={submitOrganization} className="space-y-4">
        <TextField
          label="Organization code"
          hint="Your administrator gives you this code, or a link that has it. You sign in at your organization and come back here for your authenticator code."
          name="organization"
          autoComplete="off"
          required
          maxLength={120}
          value={organizationCode}
          onChange={(event) => setOrganizationCode(event.target.value)}
        />
        {isProblemCode(error, "UNAUTHENTICATED") || error instanceof NothingReturned ? (
          <p role="alert" className="rounded-lg bg-negative-soft px-3 py-2 text-sm font-medium text-negative">
            Your organization&apos;s sign-in was not finished. Try again, or ask your administrator whether you are a member here.
          </p>
        ) : (
          <SignInError error={error} />
        )}
        <Button type="submit" variant="primary" size="lg" busy={busy} className="w-full">
          Continue to your organization
        </Button>
        <Button variant="ghost" className="w-full" onClick={startAgain}>
          Use email and password instead
        </Button>
      </form>
    );
  }

  if (step.name === "password") {
    return (
      <form onSubmit={submitPassword} className="space-y-4">
        <TextField
          label="Email"
          type="email"
          name="email"
          autoComplete="username"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <TextField
          label="Password"
          type="password"
          name="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <SignInError error={error} />
        <Button type="submit" variant="primary" size="lg" busy={busy} className="w-full">
          {copy.signIn}
        </Button>
        <Button
          variant="ghost"
          className="w-full"
          onClick={() => {
            setError(null);
            setStep({ name: "organization" });
          }}
        >
          Use your organization&apos;s account
        </Button>
        <p className="text-xs text-fg-muted">
          The beta is by invitation. Open your invitation link to set your password first.
        </p>
        <p className="text-xs text-fg-muted">
          Were you given a decision record?{" "}
          <Link href="/check-record" className="font-medium text-accent-text underline underline-offset-4">
            Check that it is genuine
          </Link>
          . You need no account.
        </p>
      </form>
    );
  }

  if (step.name === "code") {
    return (
      <form onSubmit={submitCode} className="space-y-4">
        {step.recovery ? (
          <TextField
            label="Recovery code"
            hint="One of the codes you saved when you set up two-step sign-in. Each works once."
            name="recovery_code"
            autoComplete="off"
            required
            maxLength={32}
            value={code}
            onChange={(event) => setCode(event.target.value)}
          />
        ) : (
          <CodeField value={code} onChange={setCode} />
        )}
        <SignInError error={error} />
        <Button type="submit" variant="primary" size="lg" busy={busy} className="w-full">
          Continue
        </Button>
        <Button
          variant="ghost"
          className="w-full"
          onClick={() => {
            setCode("");
            setError(null);
            setStep({ name: "code", recovery: !step.recovery });
          }}
        >
          {step.recovery ? "Use my authenticator app instead" : "Use a recovery code instead"}
        </Button>
        <Button variant="ghost" className="w-full" onClick={startAgain}>
          Start again
        </Button>
      </form>
    );
  }

  if (step.name === "enrol") {
    return (
      <form onSubmit={submitEnrolment} className="space-y-4">
        <p className="text-sm text-fg-muted">
          Two-step sign-in is required. Scan this with an authenticator app, then enter the code it shows.
        </p>
        <div className="flex justify-center">
          <QrCode text={step.enrolment.otpauth_uri} label="QR code for your authenticator app" />
        </div>
        <p className="text-sm">
          <span className="text-fg-muted">Cannot scan? Type this key into the app: </span>
          <code className="num font-semibold break-all">{step.enrolment.secret}</code>
        </p>
        <CodeField value={code} onChange={setCode} />
        <SignInError error={error} />
        <Button type="submit" variant="primary" size="lg" busy={busy} className="w-full">
          Turn on two-step sign-in
        </Button>
        <Button variant="ghost" className="w-full" onClick={startAgain}>
          Start again
        </Button>
      </form>
    );
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-fg-muted">
        Save these recovery codes somewhere safe. Each one signs you in once if you lose your authenticator app.
        They are shown only now.
      </p>
      <ul className="num grid grid-cols-2 gap-2 rounded-lg bg-subtle p-3 text-sm font-semibold">
        {step.codes.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
      <CheckboxField label="I have saved these codes" checked={saved} onChange={(event) => setSaved(event.target.checked)} />
      <Button variant="primary" size="lg" className="w-full" disabled={!saved} onClick={finish}>
        Continue to {brand.shortName}
      </Button>
    </div>
  );
}

/** Set by this site's own server, which knows when the cookie that links the steps is gone. */
function hasExpired(error: unknown): boolean {
  return error instanceof ApiProblemError && (error.problem.reason_codes ?? []).includes("SIGN_IN_EXPIRED");
}

function isProblemCode(error: unknown, code: Schemas["ErrorCode"]): boolean {
  return error instanceof ApiProblemError && error.code === code;
}

function CodeField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <TextField
      label="Six-digit code"
      hint="From your authenticator app."
      name="code"
      inputMode="numeric"
      autoComplete="one-time-code"
      pattern="[0-9]{6}"
      maxLength={6}
      required
      autoFocus
      value={value}
      onChange={(event) => onChange(event.target.value.replaceAll(/\D/g, ""))}
    />
  );
}

/** Sign-in refusals say as little as the server does: one message for any wrong detail. */
function SignInError({ error }: { error: unknown }) {
  if (!error) return null;
  if (hasExpired(error)) {
    return (
      <p role="alert" className="rounded-lg bg-warning-soft px-3 py-2 text-sm font-medium text-warning">
        That took too long. Start again.
      </p>
    );
  }
  if (isProblemCode(error, "UNAUTHENTICATED")) {
    return (
      <p role="alert" className="rounded-lg bg-negative-soft px-3 py-2 text-sm font-medium text-negative">
        Those details were not accepted. Check them and try again.
      </p>
    );
  }
  return <FormError error={error} />;
}
