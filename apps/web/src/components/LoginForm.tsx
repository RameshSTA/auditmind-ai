"use client";

import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import React, { useEffect, useRef, useState, type FormEvent } from "react";

import { bffGet, bffPost } from "@/lib/client-api";
import { isValidEmailAddress } from "@/lib/login-flow";
import { ssoNoteVisible, ssoProviderConfigured } from "@/lib/sso";
import type { SsoProviderStatus } from "@/lib/types";
import { SIGNUP_ROLES } from "@/lib/types";
import {
  isWebAuthnAvailable,
  serializeAssertionCredential,
  toRequestOptions,
  type PasskeyRequestOptions,
} from "@/lib/webauthn";
import { ErrorNotice } from "@/components/ui";

type Mode = "signin" | "create";
type SignInStep = "email" | "password" | "mfa";

/**
 * Sign in / create account: a centred white card, "Log in" heading, Google and Microsoft
 * buttons first, an "or" divider, email first, then the password on the next step — no
 * password field on the first step.
 *
 * The SSO buttons are enabled only when the deployment reports that provider as configured
 * (`GET /api/auth/sso/providers`); otherwise they stay disabled with a plain note — never
 * presented as working. Passkey sign-in uses the browser's WebAuthn ceremony against the
 * API's real verification; when the password step returns `mfa_required`, the form shows the
 * authenticator-code step instead of signing in.
 */
export function LoginForm({
  initialMode,
  demoEmails,
  demoPassword,
}: {
  initialMode: Mode;
  demoEmails: readonly string[];
  demoPassword: string;
}) {
  const [mode, setMode] = useState<Mode>(initialMode);
  const [showDemo, setShowDemo] = useState(false);

  return (
    <div className="login-card-wrap">
      <div className="login-card">
        {mode === "signin" ? (
          <SignInCard onSwitchToCreate={() => setMode("create")} />
        ) : (
          <CreateAccountCard onSwitchToSignIn={() => setMode("signin")} />
        )}
      </div>

      {demoEmails.length > 0 ? (
      <div className="mt-4 text-center">
        <button
          type="button"
          className="muted underline decoration-dotted underline-offset-2"
          onClick={() => setShowDemo((v) => !v)}
        >
          {showDemo ? "Hide demo accounts" : "Want to explore first? Use a demo account"}
        </button>
        {showDemo ? (
          <div className="fade-in card mt-3 text-left">
            <p className="muted">
              Every demo account is a real, seeded sign-in — password{" "}
              <span className="mono">{demoPassword}</span>
            </p>
            <ul className="mono mt-2 grid gap-1 text-xs text-ink-secondary">
              {demoEmails.map((email) => (
                <li key={email}>{email}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
      ) : null}

      <div className="mt-4 flex items-center justify-center gap-4 text-xs">
        <Link href="/privacy" className="muted no-underline hover:underline">
          Privacy Notice
        </Link>
        <Link href="/terms" className="muted no-underline hover:underline">
          Terms of Use
        </Link>
      </div>
    </div>
  );
}

/**
 * The two SSO buttons. Enabled only when the deployment reports the provider as configured;
 * otherwise disabled with a plain note. When enabled they are links to the BFF start route,
 * which redirects to the provider's authorization page.
 */
function SsoButtons() {
  const [providers, setProviders] = useState<SsoProviderStatus[] | null>(null);

  useEffect(() => {
    let cancelled = false;
    bffGet<SsoProviderStatus[]>("/api/auth/sso/providers")
      .then((list) => {
        if (!cancelled) setProviders(list);
      })
      .catch(() => {
        if (!cancelled) setProviders([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const configured = (name: string) => ssoProviderConfigured(providers, name);

  return (
    <div className="grid gap-2.5">
      {configured("google") ? (
        <a className="btn login-sso" href="/api/auth/sso/google/start">
          <GoogleMark />
          Continue with Google
        </a>
      ) : (
        <button type="button" className="btn login-sso" disabled aria-disabled="true">
          <GoogleMark />
          Continue with Google
        </button>
      )}
      {configured("microsoft") ? (
        <a className="btn login-sso" href="/api/auth/sso/microsoft/start">
          <MicrosoftMark />
          Continue with Microsoft
        </a>
      ) : (
        <button type="button" className="btn login-sso" disabled aria-disabled="true">
          <MicrosoftMark />
          Continue with Microsoft
        </button>
      )}
      {providers === null ? (
        <p className="muted text-center text-xs">Checking sign-in options…</p>
      ) : null}
      {ssoNoteVisible(providers) ? (
        <p className="muted text-center text-xs">
          Google and Microsoft sign-in aren&apos;t connected in this deployment yet — continue
          with email below.
        </p>
      ) : null}
    </div>
  );
}

function PasskeySignInButton({ email }: { email: string }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // WebAuthn support is a browser fact the server cannot know. Deciding it during render made the
  // server HTML (no button) differ from the first client render (button) — a hydration mismatch —
  // so it is resolved after mount instead.
  const [supported, setSupported] = useState(false);
  useEffect(() => setSupported(isWebAuthnAvailable()), []);

  async function signInWithPasskey() {
    setError(null);
    setBusy(true);
    try {
      const started = await bffPost<PasskeyRequestOptions>("/api/auth/passkeys/login/start", {
        email: email || null,
      });
      const credential = (await navigator.credentials.get({
        publicKey: toRequestOptions(started),
      })) as PublicKeyCredential | null;
      if (!credential) throw new Error("No passkey was selected.");
      await bffPost<{ ok: true }>("/api/auth/passkeys/login/finish", {
        challenge_id: started.challenge_id,
        ...serializeAssertionCredential(credential),
      });
      window.location.href = "/engagements";
    } catch (err) {
      setError(err instanceof Error ? err.message : "Passkey sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  if (!supported) return null;
  return (
    <div className="grid gap-1.5">
      <button
        type="button"
        className="btn w-full py-2.5"
        onClick={signInWithPasskey}
        disabled={busy}
      >
        {busy ? "Waiting for your passkey…" : "Sign in with a passkey"}
      </button>
      {error ? <p className="text-xs text-[#d93025]">{error}</p> : null}
    </div>
  );
}

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M23.5 12.27c0-.85-.08-1.66-.22-2.45H12v4.64h6.45a5.52 5.52 0 0 1-2.39 3.62v3h3.87c2.26-2.09 3.57-5.16 3.57-8.81Z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.96-1.07 7.94-2.91l-3.87-3c-1.07.72-2.44 1.15-4.07 1.15-3.13 0-5.78-2.11-6.73-4.96H1.29v3.1A12 12 0 0 0 12 24Z"
      />
      <path
        fill="#FBBC05"
        d="M5.27 14.28A7.2 7.2 0 0 1 4.89 12c0-.79.14-1.56.38-2.28v-3.1H1.29a12 12 0 0 0 0 10.76l3.98-3.1Z"
      />
      <path
        fill="#EA4335"
        d="M12 4.77c1.76 0 3.34.6 4.58 1.79l3.44-3.44A11.98 11.98 0 0 0 12 0 12 12 0 0 0 1.29 6.62l3.98 3.1C6.22 6.88 8.87 4.77 12 4.77Z"
      />
    </svg>
  );
}

function MicrosoftMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <rect width="11" height="11" fill="#F25022" />
      <rect x="13" width="11" height="11" fill="#7FBA00" />
      <rect y="13" width="11" height="11" fill="#00A4EF" />
      <rect x="13" y="13" width="11" height="11" fill="#FFB900" />
    </svg>
  );
}

function OrDivider() {
  return (
    <div className="login-divider" aria-hidden="true">
      <span>or</span>
    </div>
  );
}

/**
 * The email step's only decision: a valid email advances to the password
 * step, anything else stays on the email step. Pure, so the step
 * transition is unit-testable without a DOM.
 */
export function resolveEmailStep(email: string): "email" | "password" {
  return isValidEmailAddress(email) ? "password" : "email";
}

function SignInCard({ onSwitchToCreate }: { onSwitchToCreate: () => void }) {
  const [step, setStep] = useState<SignInStep>("email");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [mfaChallengeId, setMfaChallengeId] = useState<string | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [useRecoveryCode, setUseRecoveryCode] = useState(false);

  // Step transitions: each step fades/slides in (keyed `.view-enter`
  // wrapper below) and focus moves to the step's first field, so a
  // keyboard or screen-reader user lands on the new step instead of the
  // old one. Skipped on the first render — the email step is the page's
  // starting point, not a transition.
  const stepRef = useRef<HTMLDivElement | null>(null);
  const mountedRef = useRef(false);
  useEffect(() => {
    if (!mountedRef.current) {
      mountedRef.current = true;
      return;
    }
    stepRef.current?.querySelector("input")?.focus();
  }, [step]);

  const signIn = useMutation({
    mutationFn: () =>
      bffPost<{ ok?: true; mfa_required?: boolean; challenge_id?: string }>(
        "/api/auth/login",
        { email, password },
      ),
    onSuccess: (result) => {
      if (result.mfa_required && result.challenge_id) {
        setMfaChallengeId(result.challenge_id);
        setMfaCode("");
        setStep("mfa");
        return;
      }
      window.location.href = "/engagements";
    },
  });

  const completeMfa = useMutation({
    mutationFn: () =>
      bffPost<{ ok: true }>("/api/auth/mfa", {
        challenge_id: mfaChallengeId,
        ...(useRecoveryCode ? { recovery_code: mfaCode } : { code: mfaCode }),
      }),
    onSuccess: () => {
      window.location.href = "/engagements";
    },
  });

  function continueWithEmail(e: FormEvent) {
    e.preventDefault();
    if (resolveEmailStep(email) !== "password") {
      setEmailError("Enter a valid work email address to continue.");
      return;
    }
    setEmailError(null);
    setStep("password");
  }

  function useDifferentAccount() {
    setEmail("");
    setPassword("");
    setEmailError(null);
    setMfaChallengeId(null);
    setMfaCode("");
    signIn.reset();
    completeMfa.reset();
    setStep("email");
  }

  return (
    <div>
      <h1 className="text-center text-2xl font-medium text-ink">Log in</h1>

      {/* key={step} re-mounts the step so the .view-enter entrance replays
          on every transition; the wrapper also gives the focus effect a
          stable root to find the step's first field in. */}
      <div key={step} className="view-enter" ref={stepRef}>
      {step === "email" ? (
        <form className="mt-6 grid gap-3" onSubmit={continueWithEmail} noValidate>
          <SsoButtons />
          <OrDivider />
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            Email
            <input
              className="field"
              type="email"
              autoComplete="email"
              placeholder="you@company.com"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                setEmailError(null);
              }}
              required
              autoFocus
            />
          </label>
          {emailError ? <p className="text-xs text-[#d93025]">{emailError}</p> : null}
          <button className="btn btn-primary mt-1 w-full py-2.5" type="submit">
            Continue with email
          </button>
          <PasskeySignInButton email={email} />
        </form>
      ) : step === "mfa" ? (
        <form
          className="mt-6 grid gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (mfaCode) completeMfa.mutate();
          }}
        >
          <div className="card !p-3 text-center">
            <p className="muted text-xs">Signing in as</p>
            <p className="mono mt-0.5 break-all text-sm text-ink">{email}</p>
          </div>
          <p className="muted text-center text-sm">
            {useRecoveryCode
              ? "Enter one of your recovery codes. It can only be used once."
              : "Enter the 6-digit code from your authenticator app."}
          </p>
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            {useRecoveryCode ? "Recovery code" : "Authenticator code"}
            <input
              className="field mono"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder={useRecoveryCode ? "XXXX-XXXX" : "123456"}
              value={mfaCode}
              onChange={(e) => setMfaCode(e.target.value)}
              required
              autoFocus
            />
          </label>
          <button
            className="btn btn-primary mt-1 w-full py-2.5"
            type="submit"
            disabled={completeMfa.isPending}
          >
            {completeMfa.isPending ? "Verifying…" : "Verify and sign in"}
          </button>
          <button
            type="button"
            className="muted text-xs underline"
            onClick={() => {
              setUseRecoveryCode((v) => !v);
              setMfaCode("");
            }}
          >
            {useRecoveryCode ? "Use an authenticator code instead" : "Use a recovery code instead"}
          </button>
          <button
            type="button"
            className="muted text-xs underline"
            onClick={useDifferentAccount}
          >
            Use a different account
          </button>
          {completeMfa.error ? <ErrorNotice error={completeMfa.error} /> : null}
        </form>
      ) : (
        <form
          className="mt-6 grid gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (password) signIn.mutate();
          }}
        >
          <div className="card !p-3 text-center">
            <p className="muted text-xs">Signing in as</p>
            <p className="mono mt-0.5 break-all text-sm text-ink">{email}</p>
            <button
              type="button"
              className="muted mt-1 text-xs underline"
              onClick={useDifferentAccount}
            >
              Use a different account
            </button>
          </div>
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            Password
            <input
              className="field"
              type="password"
              autoComplete="current-password"
              placeholder="Your password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              autoFocus
            />
          </label>
          <button className="btn btn-primary mt-1 w-full py-2.5" type="submit" disabled={signIn.isPending}>
            {signIn.isPending ? "Signing in…" : "Sign in"}
          </button>
          <p className="muted text-center text-xs">
            Forgot your password? There is no self-service reset in this deployment — ask your
            workspace admin.
          </p>
          <button
            type="button"
            className="muted text-xs underline"
            onClick={useDifferentAccount}
          >
            Use a different account
          </button>
          {signIn.error ? <ErrorNotice error={signIn.error} /> : null}
        </form>
      )}
      </div>

      <p className="muted mt-5 text-center text-xs">
        New to Evidline?{" "}
        <button type="button" className="underline" onClick={onSwitchToCreate}>
          Create an account
        </button>
      </p>
    </div>
  );
}

function CreateAccountCard({ onSwitchToSignIn }: { onSwitchToSignIn: () => void }) {
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState(SIGNUP_ROLES[0]?.value ?? "Auditor");

  const register = useMutation({
    mutationFn: () =>
      bffPost<{ ok: true }>("/api/auth/register", {
        email,
        password,
        display_name: displayName,
        role,
      }),
    onSuccess: () => {
      window.location.href = "/engagements";
    },
  });

  return (
    <div>
      <h1 className="text-center text-2xl font-medium text-ink">Create account</h1>
      <p className="muted mt-2 text-center text-sm">
        Tell us your role — it decides what you can do here.
      </p>
      {/* SSO first, like sign-in: a successful SSO sign-in provisions the
          account just in time, so the same buttons create the account. */}
      <div className="mt-6">
        <SsoButtons />
      </div>
      <OrDivider />
      <form
        className="mt-6 grid gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (displayName.trim() && email.trim() && password) register.mutate();
        }}
      >
        <label className="grid gap-1 text-xs font-medium text-ink-secondary">
          Full name
          <input
            className="field"
            autoComplete="name"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            required
          />
        </label>
        <label className="grid gap-1 text-xs font-medium text-ink-secondary">
          Work email
          <input
            className="field"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        <label className="grid gap-1 text-xs font-medium text-ink-secondary">
          Password
          <input
            className="field"
            type="password"
            autoComplete="new-password"
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        <fieldset className="grid gap-1.5">
          <legend className="mb-1 text-xs font-medium text-ink-secondary">Your role</legend>
          {SIGNUP_ROLES.map((r) => (
            <label
              key={r.value}
              className={`flex cursor-pointer items-start gap-2.5 rounded border px-3 py-2 text-sm ${role === r.value ? "border-ink" : "border-line-strong"}`}
            >
              <input
                className="mt-1"
                type="radio"
                name="role"
                value={r.value}
                checked={role === r.value}
                onChange={() => setRole(r.value)}
              />
              <span>
                <span className="block font-medium">{r.label}</span>
                <span className="muted block">{r.description}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <button className="btn btn-primary mt-1 w-full py-2.5" type="submit" disabled={register.isPending}>
          {register.isPending ? "Creating account…" : "Create account"}
        </button>
        {register.error ? <ErrorNotice error={register.error} /> : null}
      </form>
      <p className="muted mt-5 text-center text-xs">
        Already have an account?{" "}
        <button type="button" className="underline" onClick={onSwitchToSignIn}>
          Sign in
        </button>
      </p>
    </div>
  );
}
