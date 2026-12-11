"use client";

import React, { useCallback, useEffect, useState } from "react";

import { bffDelete, bffGet, bffPost, BffError } from "@/lib/client-api";
import type { PasskeySummary, SessionSummary, TotpStatus } from "@/lib/types";
import {
  isWebAuthnAvailable,
  serializeRegistrationCredential,
  toCreationOptions,
  type PasskeyCreationOptions,
} from "@/lib/webauthn";
import { ErrorNotice } from "@/components/ui";

/**
 * Security settings: passkeys, authenticator-app sign-in (TOTP), recovery codes, and signed-in
 * sessions (devices). Every action here goes through the BFF to the API's auth-wave endpoints;
 * secrets (the TOTP secret, recovery codes) are shown exactly once, at generation, and never
 * stored in the browser.
 */
export function SecurityPanel() {
  const [totp, setTotp] = useState<TotpStatus | null>(null);
  const [passkeys, setPasskeys] = useState<PasskeySummary[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [error, setError] = useState<BffError | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [totpStatus, passkeyList, sessionList] = await Promise.all([
        bffGet<TotpStatus>("/api/auth/mfa/totp/status"),
        bffGet<PasskeySummary[]>("/api/auth/passkeys"),
        bffGet<SessionSummary[]>("/api/auth/sessions"),
      ]);
      setTotp(totpStatus);
      setPasskeys(passkeyList);
      setSessions(sessionList);
    } catch (err) {
      setError(err instanceof BffError ? err : null);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return (
    <div className="grid gap-5">
      {error ? <ErrorNotice error={error} /> : null}
      {notice ? <p className="text-sm text-ink">{notice}</p> : null}
      <TotpSection
        totp={totp}
        onChanged={(message) => {
          setNotice(message);
          refresh();
        }}
        onError={setError}
      />
      <PasskeySection
        passkeys={passkeys}
        onChanged={(message) => {
          setNotice(message);
          refresh();
        }}
        onError={setError}
      />
      <SessionSection
        sessions={sessions}
        onChanged={(message) => {
          setNotice(message);
          refresh();
        }}
        onError={setError}
      />
    </div>
  );
}

function TotpSection({
  totp,
  onChanged,
  onError,
}: {
  totp: TotpStatus | null;
  onChanged: (message: string) => void;
  onError: (error: BffError | null) => void;
}) {
  const [enrolment, setEnrolment] = useState<{ secret: string; provisioning_uri: string } | null>(
    null,
  );
  const [code, setCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [showForceReenrol, setShowForceReenrol] = useState(false);
  const [password, setPassword] = useState("");
  const [reason, setReason] = useState("");

  async function enrol() {
    setBusy(true);
    try {
      const started = await bffPost<{ secret: string; provisioning_uri: string }>(
        "/api/auth/mfa/totp/enrol",
      );
      setEnrolment(started);
      setRecoveryCodes(null);
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function confirm() {
    setBusy(true);
    try {
      const result = await bffPost<{ recovery_codes: string[] }>("/api/auth/mfa/totp/confirm", {
        code,
      });
      setRecoveryCodes(result.recovery_codes);
      setEnrolment(null);
      setCode("");
      onChanged("Authenticator-app sign-in is enabled. Save your recovery codes somewhere safe.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function disable() {
    setBusy(true);
    try {
      await bffPost("/api/auth/mfa/totp/disable", { code });
      setCode("");
      onChanged("Authenticator-app sign-in is disabled.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function regenerate() {
    setBusy(true);
    try {
      const result = await bffPost<{ recovery_codes: string[] }>(
        "/api/auth/mfa/recovery-codes/regenerate",
        { code },
      );
      setRecoveryCodes(result.recovery_codes);
      setCode("");
      onChanged("New recovery codes issued — the old ones no longer work.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function forceReenrol() {
    setBusy(true);
    try {
      await bffPost("/api/auth/mfa/totp/force-reenrol", { password, reason });
      setPassword("");
      setReason("");
      setShowForceReenrol(false);
      setCode("");
      onChanged(
        "Authenticator reset — enrol a fresh authenticator app below. Your old codes no longer work.",
      );
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2 className="text-lg font-medium">Authenticator app</h2>
      <p className="muted mt-1 text-sm">
        A 6-digit code from an authenticator app on your phone as a second factor when you sign
        in with your password.
      </p>
      {totp === null ? (
        <p className="muted mt-3 text-sm">Loading…</p>
      ) : totp.enabled ? (
        <div className="mt-3 grid gap-3">
          <p className="text-sm">
            Enabled — {totp.recovery_codes_remaining} recovery code
            {totp.recovery_codes_remaining === 1 ? "" : "s"} remaining.
          </p>
          {totp.key_rotation_pending ? (
            <p className="text-sm">
              Your authenticator secret is stored under a previous encryption key. It still
              works, and it will be moved to the current key automatically the next time you
              sign in with a code.
            </p>
          ) : null}
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            Current code (to disable or regenerate recovery codes)
            <input
              className="field mono"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="btn" type="button" onClick={regenerate} disabled={busy || !code}>
              Regenerate recovery codes
            </button>
            <button className="btn" type="button" onClick={disable} disabled={busy || !code}>
              Disable
            </button>
          </div>
          <div className="mt-1">
            <button
              className="btn"
              type="button"
              onClick={() => setShowForceReenrol((v) => !v)}
              disabled={busy}
            >
              {showForceReenrol ? "Cancel reset" : "Lost access to your authenticator app?"}
            </button>
            {showForceReenrol ? (
              <div className="mt-3 grid gap-3">
                <p className="text-sm">
                  Only use this when your authenticator app is gone and its key cannot be
                  recovered. It deletes your authenticator enrolment and all recovery codes —
                  you will enrol a fresh app afterwards. Your password is required, and the
                  reset is recorded with the reason you give.
                </p>
                <label className="grid gap-1 text-xs font-medium text-ink-secondary">
                  Password
                  <input
                    className="field"
                    type="password"
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </label>
                <label className="grid gap-1 text-xs font-medium text-ink-secondary">
                  Reason for the reset
                  <input
                    className="field"
                    type="text"
                    placeholder="e.g. phone lost, old key unrecoverable"
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                <div>
                  <button
                    className="btn btn-primary"
                    type="button"
                    onClick={forceReenrol}
                    disabled={busy || !password || !reason.trim()}
                  >
                    Reset authenticator
                  </button>
                </div>
              </div>
            ) : null}
          </div>
        </div>
      ) : enrolment ? (
        <div className="mt-3 grid gap-3">
          <p className="text-sm">
            Scan this URI with your authenticator app, or type the secret in manually. The secret
            is shown only here, only now.
          </p>
          <p className="mono break-all text-sm">{enrolment.provisioning_uri}</p>
          <p className="mono text-sm">Secret: {enrolment.secret}</p>
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            Code from your authenticator app
            <input
              className="field mono"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <div>
            <button className="btn btn-primary" type="button" onClick={confirm} disabled={busy || !code}>
              Confirm and enable
            </button>
          </div>
        </div>
      ) : (
        <div className="mt-3">
          <button className="btn btn-primary" type="button" onClick={enrol} disabled={busy}>
            {busy ? "Starting…" : "Enable authenticator app"}
          </button>
        </div>
      )}
      {recoveryCodes ? (
        <div className="card card-warn mt-3">
          <p className="text-sm font-medium">Recovery codes — save these now</p>
          <p className="muted mt-1 text-sm">
            Each code works once, if you lose access to your authenticator app. They are never
            shown again.
          </p>
          <ul className="mono mt-2 grid gap-1 text-sm">
            {recoveryCodes.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

function PasskeySection({
  passkeys,
  onChanged,
  onError,
}: {
  passkeys: PasskeySummary[];
  onChanged: (message: string) => void;
  onError: (error: BffError | null) => void;
}) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);

  async function register() {
    if (!isWebAuthnAvailable()) {
      onError(null);
      return;
    }
    setBusy(true);
    try {
      const started = await bffPost<PasskeyCreationOptions>(
        "/api/auth/passkeys/registration/start",
      );
      const credential = (await navigator.credentials.create({
        publicKey: toCreationOptions(started),
      })) as PublicKeyCredential | null;
      if (!credential) throw new Error("No passkey was created.");
      await bffPost("/api/auth/passkeys/registration/finish", {
        challenge_id: started.challenge_id,
        ...serializeRegistrationCredential(credential),
        name: name.trim() || "Passkey",
      });
      setName("");
      onChanged("Passkey registered — you can sign in with it from the login page.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function remove(credentialId: string) {
    setBusy(true);
    try {
      await bffDelete(`/api/auth/passkeys/${encodeURIComponent(credentialId)}`);
      onChanged("Passkey removed.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2 className="text-lg font-medium">Passkeys</h2>
      <p className="muted mt-1 text-sm">
        Sign in with your device — fingerprint, face, or PIN — instead of a password. Passkeys
        are phishing-resistant: they only work on this site.
      </p>
      {passkeys.length === 0 ? (
        <p className="muted mt-3 text-sm">No passkeys yet.</p>
      ) : (
        <ul className="mt-3 grid gap-2">
          {passkeys.map((p) => (
            <li key={p.credential_id} className="flex items-center justify-between gap-3 text-sm">
              <span>
                <span className="font-medium">{p.name}</span>{" "}
                <span className="muted">
                  · used {p.sign_count} time{p.sign_count === 1 ? "" : "s"}
                  {p.last_used_at ? ` · last used ${p.last_used_at.slice(0, 10)}` : ""}
                </span>
              </span>
              <button
                type="button"
                className="muted text-xs underline"
                onClick={() => remove(p.credential_id)}
                disabled={busy}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      {isWebAuthnAvailable() ? (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="grid gap-1 text-xs font-medium text-ink-secondary">
            Name this passkey
            <input
              className="field"
              type="text"
              placeholder="My laptop"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <button className="btn btn-primary" type="button" onClick={register} disabled={busy}>
            {busy ? "Waiting for your device…" : "Register a passkey"}
          </button>
        </div>
      ) : (
        <p className="muted mt-3 text-sm">This browser doesn&apos;t support passkeys.</p>
      )}
    </section>
  );
}

function SessionSection({
  sessions,
  onChanged,
  onError,
}: {
  sessions: SessionSummary[];
  onChanged: (message: string) => void;
  onError: (error: BffError | null) => void;
}) {
  const [busy, setBusy] = useState(false);

  async function revoke(sessionId: string) {
    setBusy(true);
    try {
      await bffDelete(`/api/auth/sessions/${encodeURIComponent(sessionId)}`);
      onChanged("Session revoked — that device is signed out.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  async function revokeAll() {
    setBusy(true);
    try {
      await bffPost("/api/auth/sessions/revoke-all");
      onChanged("All sessions revoked — sign in again on every device.");
    } catch (err) {
      onError(err instanceof BffError ? err : null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <h2 className="text-lg font-medium">Signed-in sessions</h2>
      <p className="muted mt-1 text-sm">
        Every device signed in as you. Revoking a session signs that device out immediately; a
        stolen refresh token being replayed revokes its whole family automatically.
      </p>
      {sessions.length === 0 ? (
        <p className="muted mt-3 text-sm">No sessions.</p>
      ) : (
        <ul className="mt-3 grid gap-2">
          {sessions.map((s) => (
            <li key={s.session_id} className="flex items-center justify-between gap-3 text-sm">
              <span>
                <span className="font-medium">{s.device_label || "Unknown device"}</span>{" "}
                <span className="muted">
                  · {s.ip_address} · since {s.created_at.slice(0, 10)}
                  {s.revoked ? " · revoked" : ""}
                </span>
              </span>
              {!s.revoked ? (
                <button
                  type="button"
                  className="muted text-xs underline"
                  onClick={() => revoke(s.session_id)}
                  disabled={busy}
                >
                  Revoke
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      <div className="mt-3">
        <button className="btn" type="button" onClick={revokeAll} disabled={busy}>
          Sign out everywhere
        </button>
      </div>
    </section>
  );
}
