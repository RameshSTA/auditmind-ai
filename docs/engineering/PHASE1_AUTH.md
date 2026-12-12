# Phase 1 — Auth wave: passkeys, TOTP MFA, SSO, session hardening

Date: 3 Dec 2026. Status: built and unit-verified here. **Not verified live** — no live IdP, no
real authenticator hardware, no Docker, and no production deployment exist in this environment
(see "Live proof still needed" below).

## What was built

| Area | What | Where |
| --- | --- | --- |
| Passkeys (WebAuthn/FIDO2) | Real ceremony, spec-implemented with stdlib + `cryptography`: CBOR attestation parsing, rpIdHash/origin/challenge checks, `none` + `packed` attestation (self-attestation and `x5c` leaf verification), ES256/RS256/EdDSA, sign-count clone detection. **Wave D:** opt-in trusted-root validation — `x5c` chains verified against a configured PEM bundle of attestation roots, `none`/self-attestation policy knobs, `"direct"` requested when a trusted root is required | `apps/api/src/auditmind_api/identity/infrastructure/webauthn.py`, `infrastructure/attestation_trust.py`, `application/auth_service.py`, `interface/auth_router.py` (`/v1/auth/passkeys/*`) |
| TOTP MFA | RFC 6238/4226 in pure stdlib (no new dependency); enrolment with provisioning URI, verification with ±1 step window, 10 single-use bcrypt-hashed recovery codes; secret Fernet-encrypted at rest. **Wave D:** versioned Fernet key ring — secrets survive rotation (decrypt newest → oldest, re-encrypt on next successful verification, maintenance command `scripts/rotate_totp_keys.py`), forced re-enrolment only with password + audited reason (`POST /v1/auth/mfa/totp/force-reenrol`) | `identity/domain/totp.py`, `infrastructure/totp_cipher.py`, `/v1/auth/mfa/*` |
| OIDC SSO (Google + Microsoft) | Real authorization-code + PKCE (S256) flow: discovery, `state` + `nonce` bound server-side, code exchange, ID-token verification against the provider JWKS (signature, issuer, audience, expiry, nonce), link-or-provision | `identity/infrastructure/oidc.py`, `/v1/auth/sso/*` |
| Sessions | Short-lived access via the BFF session; opaque refresh tokens (SHA-256 hash stored, never the token), rotation on every refresh, reuse detection revokes the whole token family, per-device list + revoke, "sign out everywhere" | `identity/sessions` tables + `/v1/auth/refresh`, `/v1/me/sessions*` |
| Suspicious login | New device/IP on a login is recorded in `identity.login_events` with `suspicious=true` — a signal, never a block (a first login from a new laptop is legitimate) | `AuthWaveService._issue_session` |
| Per-engagement MFA | Compliance Manager / CAE can require MFA for an engagement; password login then demands the second factor even without personal TOTP. A passkey login with user verification satisfies the requirement on its own | `/v1/engagements/{id}/mfa-requirement` |
| Login | Password login is MFA-aware: returns `mfa_required` + single-use challenge id when a second factor is needed, and issues no session until it verifies. The demo account (`dev-auditor@example.dev` / `AuditMind!Demo2026`) still works through the unchanged email flow | `identity/interface/router.py` (`POST /v1/auth/login`) |
| Frontend | Login: SSO buttons enabled only when the provider reports configured, passkey sign-in, authenticator-code step (incl. recovery-code fallback). New Security page (`/settings/security`): passkeys, TOTP enrolment, recovery codes, sessions | `apps/web/src/components/LoginForm.tsx`, `SecurityPanel.tsx`, `src/app/api/auth/*` BFF routes |
| Branding | "Databricks" / "Google AI" appear **zero** times anywhere in source or docs now (grep-verified). Product is AuditMind everywhere: rising-chevrons mark, lowercase `auditmind` wordmark, assistant Ray. OAuth/WebAuthn/OIDC appear only where they describe the mechanism | see "Branding sweep" |

### No new PyPI dependencies

The WebAuthn ceremony is implemented against the spec with the standard library plus
`cryptography` (now declared explicitly in `apps/api/pyproject.toml` instead of arriving
transitively via `python-jose`). TOTP is pure stdlib. OIDC reuses `httpx` + `python-jose`.
No `py_webauthn`/`webauthn` package was installed — the downloadable `py_webauthn 0.0.8`
looked wrong for that name, and the ceremony is small enough to implement verifiably.

### Deliberate limits (read before relying on this)

- **Attestation trust roots (Wave D):** under the default policy `packed` attestation is
  verified against the leaf certificate's own key and expiry only, so attestation is a
  liveness/integrity check, not a hardware-certification check. Set
  `AUDITMIND_WEBAUTHN_ATTESTATION_REQUIRE_TRUSTED_ROOT=true` with a PEM bundle at
  `AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH` to require chains rooted in the trust store
  (self-attestation rejected, unknown roots rejected with a clear error); registration then
  requests `attestation: "direct"`. `AUDITMIND_WEBAUTHN_ATTESTATION_ALLOW_NONE=false` rejects
  `fmt` `"none"`. See `docs/engineering/passkey-attestation-totp-rotation-spark-wave-d.md`.
- **TOTP secret encryption (Wave D):** the Fernet key comes from `AUDITMIND_TOTP_ENCRYPTION_KEY`
  (or the Key Vault secret `totp-encryption-key`). If it is unset, enrolment refuses with a clear
  error instead of storing a secret in the clear. Rotation no longer needs re-enrolment: set
  `AUDITMIND_TOTP_ENCRYPTION_KEYS` to a `key-id:key,...` ring, newest first — secrets decrypt
  newest → oldest and are re-encrypted under the current key on the next successful verification
  (or in bulk via `scripts/rotate_totp_keys.py re-encrypt-all`); retire the old key only after
  `list-stale` reports zero stale enrolments. Forced re-enrolment (old key destroyed/lost) is a
  separate, audited path requiring the user's password — see the Wave D doc.
- **RLS on the new tables:** the auth tables are written *before* any user context exists
  (passkey login finishes unauthenticated, MFA is verified before the session exists, an SSO
  callback links an identity before the user is known, failed logins have no caller to bind),
  so a self-only RLS policy would reject those writes. They follow the
  `identity.credentials` precedent (migration `d4a19e6b7f31`): no RLS, least-privilege grants
  to the app role only, enforcement in the repository layer (every method filters by the
  owning `user_id` or by the SHA-256 of a presented refresh token). Existing RLS on
  `engagement_members` etc. is untouched. Migration: `f1a70001ce01` (down `e1a70003ce03`).
- **BFF session:** the browser still holds the BFF persona cookie (8 h) plus the httpOnly
  refresh-token cookie (30 d). The API never mints bearer tokens — that invariant is kept.

## Per-component pass/fail list

All run here, 3 Dec 2026, no Docker, no live services.

| Component | Test | Result |
| --- | --- | --- |
| TOTP maths | RFC 6238 vector (T=59 → `287082`), malformed codes rejected, provisioning URI shape, recovery-code format | **Pass** (4 tests) |
| WebAuthn ceremony | Registration `none` + `packed` self-attestation with a real EC P-256 test authenticator; wrong challenge rejected; wrong origin rejected; authentication round-trip + sign-count advance; replay (same counter) rejected; tampered signature rejected; CBOR round-trip | **Pass** (7 tests) |
| Auth service | Password login issues a session; wrong password rejected; TOTP enrol → login requires MFA → wrong code fails → TOTP code completes → recovery code works once, then fails; engagement MFA requirement forces MFA without TOTP; passkey register → login round-trip; passkey challenge single-use; deleting the only sign-in factor refused; refresh rotation + reuse revokes the family; new-device login flagged suspicious but allowed; SSO unconfigured refused; SSO start+finish creates/links user, second sign-in reuses the same user; SSO wrong state rejected; Fernet cipher requires a key; session revoke/list | **Pass** (15 tests) |
| HTTP layer | All 20 new routes register on the app; ruff + mypy `--strict` + import-linter contracts clean | **Pass** |
| Existing API tests | Full unit suite | **Pass** — 543 passed, 2 skipped (was 517; +26 new) |
| Frontend | vitest, `tsc --noEmit`, `next build` | **Pass** — 116 passed (was 109; +7 new), build green, `/settings/security` route present |
| Agent orchestrator | `make agent-check` (lint + typecheck + unit) | **Pass** — 269 passed (unchanged) |
| Branding | `grep -rniE "databricks\|google ai"` over `apps services docs README.md assets scripts infra` (excluding `.venv`/`node_modules`/`.next`) | **Pass** — zero matches |
| Migration | `f1a70001ce01` — **not applied to a live database** (no Docker/Postgres here) | **Not verified live** — apply with `make migrate` on the Mac and check `\dt identity.*` |
| Live IdP flows | Google/Microsoft sign-in end-to-end | **Not verified live** — no registrations exist yet (see below) |
| Real authenticator hardware | Platform authenticator / security key ceremony in a browser | **Not verified live** — needs a Mac browser + device |
| Live TOTP | Real authenticator app enrolment + login | **Not verified live** — needs the Fernet key set + a phone app |

Fixed during this wave: TOTP provisioning-URI label quoting (`:` must not be percent-encoded);
a duplicated phrase in the `Logo` comment; two `type: ignore` comments mypy flagged as unused;
the login form's SSO test, which asserted on server-rendered HTML before the async provider
fetch resolves (gating rule now covered by pure-helper tests in `apps/web/tests/auth-wave.test.ts`).

## How to run / see each item

Prerequisites on the Mac: Docker running, then `make dev` (applies migrations incl.
`f1a70001ce01`, seeds the demo engagement). Set `AUDITMIND_TOTP_ENCRYPTION_KEY` first
(generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).

- **Passkey:** sign in as the demo user → Settings → Security → "Register a passkey" → use the
  browser/device prompt → sign out → "Sign in with a passkey" on the login page.
- **TOTP:** Settings → Security → "Enable authenticator app" → scan the URI / type the secret
  into an authenticator app → enter the 6-digit code → save the 10 recovery codes shown once.
  Sign out and back in: after the password step the code step appears.
- **Recovery code:** on the code step, "Use a recovery code instead" → enter e.g. `XXXX-XXXX`.
- **Sessions:** Settings → Security → "Signed-in sessions" lists devices; Revoke signs a device
  out; "Sign out everywhere" revokes all.
- **Per-engagement MFA:** as Compliance Manager / CAE, `PUT /v1/engagements/{id}/mfa-requirement`
  `{"mfa_required": true}` — members without a second factor are then asked for one at login.
- **SSO buttons:** on the login page they stay disabled with the note until the registrations
  below exist and the env vars are set; then they become links that start the real flow.
- **Refresh rotation:** `POST /api/auth/refresh` (BFF) rotates the refresh cookie; replaying
  the old token fails and revokes the family (check `identity.login_events` for
  `session.refresh_token_reused`).
- **Audit of auth:** `identity.login_events` rows (`login.password.success`,
  `login.mfa.success/failed`, `login.passkey.success`, `passkey.registered`,
  `mfa.totp.enabled/disabled`, `session.refreshed`, `session.refresh_token_reused`,
  `login.sso.google.success`, …) with `suspicious=true` on new device/IP.

## IdP registrations the user must do himself

Nothing here can create these — they live in his own Google Cloud and Microsoft accounts.
Until they exist, the SSO buttons stay honestly disabled.

### Google (Google Cloud Console)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) → select (or create) a
   project → **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
2. Application type: **Web application**. Name: `AuditMind` (any name; it is what users see
   on the consent screen — keep it `AuditMind`).
3. **Authorized JavaScript origins:** the app origin, e.g. `http://localhost:3000` for local
   dev (add the real deployed origin later, e.g. `https://app.auditmind.example`).
4. **Authorized redirect URIs** — must match exactly, no trailing slash:
   `http://localhost:3000/api/auth/sso/google/callback` (add the deployed-origin equivalent
   later, e.g. `https://app.auditmind.example/api/auth/sso/google/callback`).
5. **OAuth consent screen:** configure it (user type External, app name `AuditMind`) and add
   the scopes `openid`, `profile`, `email` — no other scopes. Add yourself as a test user
   while the app is in Testing.
6. Copy the **Client ID** and **Client secret** into the deployment environment:
   `AUDITMIND_GOOGLE_CLIENT_ID`, `AUDITMIND_GOOGLE_CLIENT_SECRET`, and set
   `AUDITMIND_GOOGLE_REDIRECT_URI` to the exact redirect URI from step 4.
7. Verify: the login page's "Continue with Google" button becomes a link; sign in with a
   Google account; a new local user is created (or the existing account with the same email
   is linked) and lands in the workspace.

### Microsoft (Microsoft Entra)

1. Go to [Microsoft Entra admin center](https://entra.microsoft.com/) → **Identity →
   Applications → App registrations → New registration**.
2. Name: `AuditMind`. Supported account types: **Accounts in any organizational directory
   (Any Microsoft Entra ID tenant - Multitenant)** — or "Personal Microsoft accounts" as
   well if personal accounts should be able to sign in (that changes the tenant to
   `common`; the default here is `common`).
3. Redirect URI (platform **Web**): `http://localhost:3000/api/auth/sso/microsoft/callback`
   (add the deployed-origin equivalent later).
4. After creation, note the **Application (client) ID** and **Directory (tenant) ID**.
5. **Certificates & secrets → New client secret** (24 months max, note the expiry): copy the
   **Value** immediately — it is shown once.
6. **API permissions:** `openid`, `profile`, `email` (Microsoft Graph delegated) — no other
   permissions. Grant admin consent if the tenant requires it.
7. Set in the deployment environment: `AUDITMIND_MICROSOFT_CLIENT_ID` (application id),
   `AUDITMIND_MICROSOFT_CLIENT_SECRET` (the secret value), `AUDITMIND_MICROSOFT_TENANT`
   (tenant id, or `common`), `AUDITMIND_MICROSOFT_REDIRECT_URI` (the exact redirect URI).
8. Verify: "Continue with Microsoft" becomes a link; sign in; same link-or-create behaviour
   as Google.

### Environment summary

| Variable | Value |
| --- | --- |
| `AUDITMIND_TOTP_ENCRYPTION_KEY` | Fernet key (generate as above) — required for TOTP enrolment |
| `AUDITMIND_GOOGLE_CLIENT_ID` / `AUDITMIND_GOOGLE_CLIENT_SECRET` / `AUDITMIND_GOOGLE_REDIRECT_URI` | From Google Cloud Console |
| `AUDITMIND_MICROSOFT_CLIENT_ID` / `AUDITMIND_MICROSOFT_CLIENT_SECRET` / `AUDITMIND_MICROSOFT_TENANT` / `AUDITMIND_MICROSOFT_REDIRECT_URI` | From Microsoft Entra |
| `AUDITMIND_WEBAUTHN_RP_ID` / `AUDITMIND_WEBAUTHN_ORIGIN` | Relying-party id = the registrable domain the app is served from; origin = exact scheme+host+port (defaults are the local-dev values `localhost` / `http://localhost:3000`) |

In a real deployment these secrets belong in the secret store (Key Vault names
`totp-encryption-key`, `google-client-secret`, `microsoft-client-secret` are already in
`VAULT_SECRET_MAPPING`), never in code or in chat.

## Live proof still needed on the Mac

1. `make migrate` applies `f1a70001ce01`; confirm the 8 new `identity.*` tables exist.
2. Set `AUDITMIND_TOTP_ENCRYPTION_KEY`, restart, enrol TOTP with a real authenticator app,
   sign out/in with the code, and use one recovery code.
3. Register a passkey in a real browser (platform authenticator / security key) and sign in
   with it; confirm the sign count advances in `identity.webauthn_credentials`.
4. Do the Google and Microsoft registrations above, set the env vars, and sign in with each
   once (new user + existing-email link).
5. Confirm the demo account still signs in with email/password, and that refresh-token reuse
   (replay an old refresh token) revokes the family.
6. Run `make check`, `make agent-check`, and `cd apps/web && npm test && npx tsc --noEmit &&
   npm run build` on the Mac — all green here, re-confirm after the migration applies.

## Branding sweep (3 Dec 2026)

Grep-verified zero occurrences of `databricks` / `google ai` (case-insensitive) across
`apps/`, `services/`, `docs/`, `README.md`, `assets/`, `scripts/`, `infra/` (excluding
`.venv`, `node_modules`, `.next`). 12 files changed: comments, one `aria-label`, and README /
`docs/engineering/KNOWLEDGE_GRAPH.md` wording now say AuditMind. The design itself (blue
`#1a73e8`, Google Sans font stack, white cards) is unchanged — only the borrowed product names
are gone. Still present, deliberately: provider model identifiers in config
(`openai/gpt-4o` in the LiteLLM gateway config and engineering docs) — those are routing
values, not product branding and not shown in the UI; "Google"/"Microsoft" only as the SSO
provider names on the sign-in buttons, and "Entra"/"Azure Key Vault" only as real integration
names. The TOTP panel no longer names example authenticator apps.
