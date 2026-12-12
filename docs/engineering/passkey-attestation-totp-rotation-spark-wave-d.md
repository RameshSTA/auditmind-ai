# Wave D — passkey attestation trust roots, TOTP key rotation, ETL on real Spark

Date: 3 Dec 2026. Status: built and unit-verified here. **Not verified live** — no Docker, no
live Postgres, no Java/PySpark, no real authenticator hardware in this environment (see "Live
proof still needed" below). No push to GitHub; HEAD is local only.

## 1. Passkey attestation — trusted-root validation

### What changed

`apps/api/src/auditmind_api/identity/infrastructure/attestation_trust.py` (new) holds the
operator's attestation policy; `infrastructure/webauthn.py` enforces it during registration
(`verify_registration(..., trust_policy=...)`, `CryptographyWebAuthnVerifier(trust_policy=...)`).
The default policy preserves the old behaviour exactly — `"none"` allowed, self-attestation
allowed, `packed` + `x5c` verified against the leaf certificate's own key and expiry only —
so existing registrations and the test authenticator keep working with no config change.

### Configuration

| Env var | Default | Meaning |
| --- | --- | --- |
| `AUDITMIND_WEBAUTHN_ATTESTATION_ALLOW_NONE` | `true` | Accept `fmt` `"none"` (no attestation statement). |
| `AUDITMIND_WEBAUTHN_ATTESTATION_REQUIRE_TRUSTED_ROOT` | `false` | When `true`, a `packed` + `x5c` chain must root in the trust store and self-attestation is rejected. |
| `AUDITMIND_WEBAUTHN_ATTESTATION_ROOTS_PATH` | _(empty)_ | Path to a PEM bundle of trusted attestation root certificates. |

Rules, all fail-closed:

- `"none"` when `ALLOW_NONE=false` → registration rejected: "Attestation format 'none' is not
  accepted by this deployment's attestation policy".
- `packed` self-attestation (no `x5c`) when `REQUIRE_TRUSTED_ROOT=true` → rejected: "Self-attestation
  is not accepted when a trusted attestation root is required".
- `packed` + `x5c` when `REQUIRE_TRUSTED_ROOT=true` → every certificate's validity window is
  checked, every link's signature is verified against the next certificate's key, each child's
  issuer must match the next certificate's subject, and the terminal certificate must be — or be
  issued by — a root in the store. Anything else → "Attestation certificate chain is not rooted
  in a trusted attestation root." An unknown root is never silently accepted.
- `REQUIRE_TRUSTED_ROOT=true` with no roots configured → every `x5c` registration is rejected
  ("no attestation roots are configured") — a misconfiguration is loud, never permissive.
- A missing or malformed roots file fails **startup** (`validate_startup_configuration`), not
  the first registration.

When `REQUIRE_TRUSTED_ROOT` is on, registration requests `attestation: "direct"` (the verifier's
`attestation_preference`) so clients send a full statement; otherwise it requests `"none"`.
`RegistrationResult` now carries `attestation_fmt` and `attestation_trusted` (true only when a
chain was verified against a trusted root), and both are recorded on the `passkey.registered`
login event.

### What happens for common authenticators

- **Platform authenticators** (Touch ID / Face ID / Windows Hello / Android) register with
  `"none"` under the default request, so they are unaffected by the trust store while
  `ALLOW_NONE` stays on. If an operator turns `ALLOW_NONE` off, they stop registering until the
  request asks for `"direct"` — and a platform authenticator that cannot produce a statement
  then fails registration with a clear error instead of silently registering.
- **Security keys** (FIDO2, `packed` + `x5c`) — the chain is verified end-to-end against the
  store. A key whose vendor root is not in the store is rejected with the untrusted-root error.
  Vendor roots come from the authenticator vendor or the FIDO Metadata Service: download the
  roots, concatenate them into one PEM bundle, point `ROOTS_PATH` at it, restart.
- **Self-attestation** proves possession of the credential key and nothing about the hardware.
  It stays allowed by default and is rejected only under a strict policy.

### Tests

`apps/api/tests/unit/test_auth_wave.py` — a test CA (self-signed root, optional intermediate,
leaf) built with `cryptography.x509`, and a `packed` + `x5c` test authenticator: trusted chain
accepted (`attestation_trusted=True`), trusted chain via intermediate accepted, untrusted root
rejected, no-roots-configured rejected, self-attestation rejected under a strict policy,
`"none"` rejected when disallowed, `"none"` accepted when explicitly configured under a strict
policy, untrusted root still accepted under the default policy (documented as permissive,
`attestation_trusted=False`), PEM bundle loading (good / missing / malformed), and the service
requesting `"direct"` under a strict policy vs `"none"` by default.

## 2. TOTP Fernet-key rotation

### What changed

`identity/infrastructure/totp_cipher.py` now holds a **versioned key ring** (newest first).
Encryption always uses the first (current) key and stamps its id on the ciphertext:
`v1.<key-id>.<fernet-token>`. The key id is stored alongside each encrypted secret in the new
`identity.totp_credentials.encryption_key_id` column (migration `fd100001ce01`, down
`fc100002ce01`; nullable — pre-rotation rows carry a bare Fernet token and keep working) and in
the ciphertext itself. Decryption tries keys newest → oldest (the stamped key first), so a
secret encrypted under a retired key still verifies after rotation. `TotpEnrollment` carries
`encryption_key_id`; the repository gained `update_encrypted_secret` (re-encrypt without
touching verified state) and `list_all` (for the maintenance command).

### Configuration

| Env var | Meaning |
| --- | --- |
| `AUDITMIND_TOTP_ENCRYPTION_KEYS` | The ring: comma-separated `key-id:base64-fernet-key` entries, **newest first** — e.g. `k202612:<key>,k202501:<key>`. Takes precedence when set. Key Vault secret `totp-encryption-keys`. |
| `AUDITMIND_TOTP_ENCRYPTION_KEY` | Single-key fallback (one-entry ring, id `"k1"`). Key Vault secret `totp-encryption-key`. |

A malformed ring fails **startup** (`validate_startup_configuration`); a bad ring never leaves
TOTP silently unusable. Key ids must be unique per rotation — never reuse an id.

### Rotation procedure (the supported path — no user action needed)

1. Generate a new key: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
2. Prepend it to the ring with a **new** id: `AUDITMIND_TOTP_ENCRYPTION_KEYS="k202612:<new>,k202501:<old>"` (or the Key Vault secret), restart the API.
3. Every secret is re-encrypted under the new key **on its next successful verification**
   (`AuthWaveService._maybe_reencrypt_totp` — login, confirm, disable and recovery-code
   regeneration all go through it; a failed verification never touches the stored secret).
   To re-encrypt immediately instead of waiting, run the maintenance command:
   `apps/api/.venv/bin/python scripts/rotate_totp_keys.py re-encrypt-all` (`--dry-run` first;
   `list-stale` shows what is still on old keys).
4. Once `list-stale` reports zero stale enrolments, drop the old key from the ring and
   restart. That is the retirement step. Secrets that were already re-encrypted keep working;
   any secret that somehow still needed the old key would fail closed at that point, which is
   why step 3 is checked first.

### Forced re-enrolment (only when the old key is destroyed or lost)

If the old key is gone, its secrets can never be decrypted again — there is no recovery, only
re-enrolment, and it must be explicit and audited, never silent:

- **Self-service:** `POST /v1/auth/mfa/totp/force-reenrol` with `{"password": "...", "reason": "..."}`
  (BFF: `/api/auth/mfa/totp/force-reenrol`; UI: Settings → Security → "Lost access to your
  authenticator app?"). Requires the user's password — a stolen session alone cannot strip MFA —
  and a non-empty reason. It deletes the enrolment and all recovery codes, records a
  `mfa.totp.forced_reenrolment` login event with the reason, and the user must enrol a fresh
  authenticator app afterwards. A failed attempt (wrong password, missing reason) leaves the
  enrolment intact.
- **Operator (passkey-only accounts have no password to present):**
  `apps/api/.venv/bin/python scripts/rotate_totp_keys.py force-reenrol-user --user-id <uuid> --reason "..."`.
  Same deletion, same audited event (operator `rotate_totp_keys.py force-reenrol-user`).

`GET /v1/auth/mfa/totp/status` now reports `key_rotation_pending` (the stored secret is not yet
under the current key — it still works); the Security panel shows a plain-language note when it
is true.

### Tests

Cipher unit tests (ring round-trip, old-key decrypt while retained, retired-key failure, legacy
bare-token decrypt, `key_id_of`, bad ring specs rejected); service tests with the **real**
cipher (enrol under `k1`, rotate to `[k2, k1]`, pending flag set, next login re-encrypts under
`k2`, retire `k1` and login still works; legacy unprefixed row survives rotation and is
re-encrypted to `v1.k202612.…`); forced re-enrolment tests (reset + audit event + re-enrolment
works; wrong password / empty reason refused and enrolment intact; no enrolment / no password
refused).

## 3. ETL on real Spark

### What changed

`etl/application/runner.py`: bronze tables are seeded with **explicit schemas**
(`_BRONZE_SCHEMAS` — name + Spark type per table, kept in step with `_BRONZE_TABLES`).
Previously seeding passed `schema=None`, and real Spark raises "can not infer schema from empty
data" on an engagement with no rows at all — a run failed before any stage ran. A Spark session
that cannot start (PySpark installed but no Java runtime — the usual failure on a fresh
machine) is now a **failed run with a clear error**, never an unhandled exception out of the
service. `execute_pipeline(..., spark_session_factory=...)` is the test/embedding seam: a
callable taking the app name and returning a session with the `SparkSession` surface the runner
uses. The same stored Spark SQL text runs in both engines; the engine is recorded on every run.

### What was verified here (no Java, no PySpark in this environment)

`apps/api/tests/unit/fake_spark.py` is a faithful fake session mirroring the real PySpark API
surface — `SparkSession.builder.master(..).appName(..).getOrCreate()`, `createDataFrame(rows,
schema=...)`, `spark.sql`, `DataFrame.count()/.limit()/.collect()/.createOrReplaceTempView()`,
`Row.asDict()` (plus `row["col"]` / `row.col` / `row[0]`) — executing against in-memory SQLite.
`apps/api/tests/unit/test_phase7_etl_spark.py` proves, with the real stored SQL: the Spark path
produces **identical stage row counts, identical gold rows and identical DQ outcomes** to
`sqlite-compat`; an empty snapshot succeeds with zero rows on both engines; a session that
cannot start is a failed run (not an exception); `pyspark-local` with no PySpark installed
fails closed the same way; the factory receives `auditmind-etl-auditmind-medallion`; the Spark
path fails fast and skips later stages; and the fake mirrors the real API surface (empty data
without a schema raises; use after `stop()` raises).

The fake proves the runner's Spark *path* — it does not prove Spark's own engine. No real
Spark run happened here: there is no Java runtime and PySpark is not installed, and installing
PySpark without a JVM would not have made a real run possible. The honest statement is in the
test file's docstring and in `docs/engineering/ETL_SPARK.md`.

### Proving the real Spark run (Mac)

```
brew install openjdk@17
export JAVA_HOME=$(/usr/libexec/java_home -v 17)
apps/api/.venv/bin/pip install "pyspark==3.5.3"
apps/api/.venv/bin/python scripts/prove_spark_etl.py
```

The script checks the preconditions (exit 2 with install instructions when Java/PySpark is
missing), runs the `auditmind-medallion` pipeline on real `pyspark-local` and on
`sqlite-compat` from the same snapshot and SQL, and exits 0 only when stage row counts, gold
rows and DQ outcomes match exactly. `GET /v1/engagements/{id}/etl/engine` reports
`pyspark-local` once PySpark is importable in the API process.

## Per-item pass/fail list (this environment, 3 Dec 2026)

| Item | Test | Result |
| --- | --- | --- |
| Attestation trusted root accepted (incl. via intermediate) | Unit, test CA + `x5c` chain | **Pass** (2 tests) |
| Attestation untrusted root / no roots / self-attestation rejected under strict policy | Unit | **Pass** (3 tests) |
| Attestation `"none"` disallowed / explicitly allowed under strict policy | Unit | **Pass** (2 tests) |
| Attestation default policy unchanged (untrusted root accepted, `trusted=False`) | Unit | **Pass** (1 test) |
| Attestation PEM bundle load (good / missing / malformed) + `"direct"` request | Unit | **Pass** (2 tests) |
| TOTP cipher ring round-trip, rotation, retirement, legacy bare token | Unit | **Pass** (2 tests) |
| TOTP secret decrypts after rotation, re-encrypts on verify, survives key retirement | Service, real cipher | **Pass** (2 tests) |
| TOTP forced re-enrolment (reset + audit + re-enrol; refusals leave enrolment intact) | Service | **Pass** (3 tests) |
| ETL Spark path produces identical gold rows to sqlite-compat | Unit, fake session, real stored SQL | **Pass** (1 test) |
| ETL empty snapshot, session-start failure, no-PySpark fail-closed, fail-fast | Unit | **Pass** (5 tests) |
| Migration `fd100001ce01` | **Not applied live** (no Docker/Postgres here) | **Not verified live** — apply with `make migrate` on the Mac |
| Real Spark local-mode run | **Not run here** (no Java, no PySpark) | **Not verified live** — `scripts/prove_spark_etl.py` on the Mac |
| Real authenticator hardware with a trusted root | **Not run here** | **Not verified live** — Mac browser + security key + vendor roots bundle |
| Live TOTP rotation against a real authenticator app | **Not run here** | **Not verified live** — needs the Fernet key set + a phone app |

## Live proof still needed (Mac)

1. `make migrate` — apply `fd100001ce01` (`encryption_key_id` on `identity.totp_credentials`),
   then check `\d identity.totp_credentials`.
2. `scripts/prove_spark_etl.py` after installing Java 17 + PySpark 3.5.3 (commands above).
3. TOTP rotation live: set a two-key ring, enrol with a real authenticator app, rotate, sign in
   (secret re-encrypts), retire the old key, sign in again.
4. Passkey attestation live: register a platform authenticator (default policy) and a security
   key under a strict policy with the vendor roots bundle; confirm the untrusted-root rejection
   with a key whose root is not in the store.
