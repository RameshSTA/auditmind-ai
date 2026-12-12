#!/usr/bin/env python3
"""Loads sample-data/ into a running engagement through the real apps/api endpoints.

Uploads every document under sample-data/documents/, embeds each one via the async
embedding-job endpoint (202 + poll), imports the transactions in
sample-data/transactions.json, then runs vendor resolution, the anomaly scan, risk
scoring, confirms one finding from the scan's planted duplicate payment (with its
invoice chunk cited as evidence), and generates a report from that confirmed finding
— the same sequence a user would trigger by hand through the UI or Ray. Nothing
here writes to Postgres directly; every row that ends up in the database went through
the same validation and chunking/embedding pipeline a real upload would.

Prerequisites:
  - The stack must be up: `docker compose -f docker-compose.yml -f docker-compose.dev-auth.yml
    up -d postgres neo4j migrate api`.
  - apps/web/scripts/seed_dev.py must have already run, so the target engagement and the
    dev-auditor persona exist.
  - `npm run dev` must be running in apps/web, since the API validates bearer tokens against
    apps/web's dev-auth JWKS endpoint (see docker-compose.dev-auth.yml) - this script mints a
    token compatible with that JWKS, but the API still has to be able to fetch it.

Usage:
  apps/api/.venv/bin/python scripts/seed_sample_data.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from jose import jwt

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DATA_DIR = REPO_ROOT / "sample-data"
API_BASE_URL = os.environ.get("AUDITMIND_API_URL", "http://localhost:8000")
# Where apps/web serves the dev-auth JWKS (3100 matches docker-compose.dev-auth.yml and run.sh).
WEB_BASE_URL = os.environ.get("AUDITMIND_WEB_URL", "http://localhost:3100")
ENGAGEMENT_ID = "00000000-0000-0000-0000-0000000000e1"

# The same throwaway dev signing key apps/web/src/server/dev-auth.ts uses, so tokens minted here
# validate against the same JWKS the API is pointed at in dev. Never used outside AUDITMIND_DEV_AUTH.
DEV_PRIVATE_KEY_PKCS8 = """-----BEGIN PRIVATE KEY-----
MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCyKGQ41kMpnQVn
I8pFJHX8+sTfw116DLYvmwytzX6y2+CuQ1FzVDLfWlg/uWf3CQ4QmWUJPbumv+7M
rJWmFEoBm7whReWDmKkXic/NK9PsNvpt8vzZsEdhYYtGQykr+oNSIehTrDpTOuAe
cOWeLPF4ULFa05WEjHTIVJROxaT4fKYLfr80Kqy7Dv5bgoCAMx0DpdG9etKVwNk+
Tjc/J58N2J3wreGJk0KQmuLaqYXFH/wmfFOCJZpZzIk6vwHEuXI3LU9JIfyDrSsN
95R0CwjAt1RrsX+dqTynLBd/2AaAkAJraju0W0y6Z2OIijTXkq0INsukvxnMBuUJ
oL7oUicdAgMBAAECggEAAsnlZmBa38a17sXdeinrxjXJ/sio6L//MA0+FxBdjdYp
lQC3wIA5EExH5QN1cE/4zji1yf294gp6EJkY+ecHu4ZhB6eiQ+Y6q1l8Yl/vwBr3
iOC3UCmqtwhXAkFgiRrcPbJggm1yjO/3Jx1+8p64eY4lyzVUT1AAL0ySSmNcmt5t
3q3iblPIl77kGK8ly/kEc+lRCT69mB/be8tA1PNQ667PtCDouPFRC1ynhRAdJ9GD
qwadYAW3uYuoMpwHaFbG53zI4TXB+VqPAA0QpszEAE7hkllAC5qa8ogwMejYJl/Y
L5bTH/NYpHRUobbX5EmAQZzqK7fVU4Yj0/t3XxzxTwKBgQD038zWkkSLNqlXjRKU
4LODqtvBWfZA/BF8noXaHx5/SGT8zeGrJOJn2S0cYuKP/UDVFRoiX9B4A0eQAoCD
VdWjIgPDJSfpaTqEgjgdci06iS/Av85YGnA7zLqkrbWCNboaZrBRHRlJg/aWvDzV
p8YlpuxkwDUoplnGJsETeipJ0wKBgQC6QJgNbiV0R0K2QosVudTBwClysoP8JtHF
8H7ha7JPz4AtUQ/Lnx4+viijD247IcBrWi65uvPpv5xe7edlQuGAkuPUmHE7YNr1
az+ErukgbSE080Ms9LtXKhmXOy/aYAyLHjg4V1Z+iqvsMGEaByYGP9lzK75g8Od4
R2lq+/LFTwKBgF9R6uOvpjzmtz6cbJpFabucO9TlFwWu2YPAFWyV5oI3hRAfeHPt
dLBmCrhdCcJxG9aWU0kEMRs2c5nsT2hQdkv9RqelBAdI7f18zykvM8nwcwU95K3J
BN1SUWkfMWORVHNIe+PnRtumIcwFVEz69RfdBXImm8rKDnIizc+uI13/AoGAQn10
yraboFsgMbintmXU0iYrpcqc25NwJ92nLgooad2FwKfDn8l6HqP8FdoYW/u8mZZk
P+HB2ZyR0kHT7Y5mumO1+dtB8RSulhZnYpKenvjWdfSx8oabqo5Y/GgguTC4yaFM
KLDlK9+NaJAM2iHbLTf2BOuE106pE4NK2up+zHkCgYEAtrWGbSi9ugVG5iDlCCnt
vgB1CQ7yawuFBlAOnVD758beAdFVpvsgQw2gQ8j3henbAV+p0X6lKtmIxycFhe/4
ZfJLyIWdJ6RGu2sf6z6ZSdK3rhWc5yNMpiiYPph5iflhA8lPQ5BkLJ8AKARGX+PO
ERYu5VnLnZeGmIwVt4Ekd7g=
-----END PRIVATE KEY-----"""

DEV_KID = "auditmind-dev-key-1"
DEV_ISSUER = "https://login.microsoftonline.com/auditmind-dev-tenant/v2.0"
DEV_AUDIENCE = "auditmind-dev-api"
DEV_TENANT = "auditmind-dev-tenant"
DEV_AUDITOR_SUBJECT = "dev-auditor"


def _prod_mode() -> bool:
    return bool(os.environ.get("AUDITMIND_SEED_SIGNING_KEY"))


def _prod_kid(pem: str) -> str:
    """RFC 7638 JWK thumbprint — the same `kid` apps/web derives for its published JWKS."""
    import base64

    from cryptography.hazmat.primitives import serialization

    public = serialization.load_pem_private_key(pem.encode(), password=None).public_key()
    numbers = public.public_numbers()  # type: ignore[attr-defined]

    def b64(n: int) -> str:
        raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    canonical = json.dumps(
        {"e": b64(numbers.e), "kty": "RSA", "n": b64(numbers.n)},
        separators=(",", ":"),
        sort_keys=True,
    )
    import hashlib

    digest = hashlib.sha256(canonical.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def mint_dev_token(
    subject: str = DEV_AUDITOR_SUBJECT, roles: list[str] | None = None
) -> str:
    if _prod_mode():
        # Production stack: sign like apps/web's mintAccessToken, using the BFF signing key the
        # caller passes in. Subjects must be real registered users (see the seed runbook).
        pem = os.environ["AUDITMIND_SEED_SIGNING_KEY"].replace("\\n", "\n")
        subject = (
            os.environ.get("AUDITMIND_SEED_REVIEWER_SUBJECT", subject)
            if roles and "FraudAnalyst" in roles
            else os.environ.get("AUDITMIND_SEED_AUDITOR_SUBJECT", subject)
        )
        now = datetime.now(tz=UTC)
        return jwt.encode(
            {
                "sub": subject,
                "aud": os.environ.get("AUDITMIND_SEED_AUDIENCE", "auditmind-api"),
                "iss": os.environ.get("AUDITMIND_SEED_ISSUER", "auditmind-bff"),
                "iat": now,
                "exp": now + timedelta(minutes=30),
                "roles": roles or ["Auditor"],
                "tid": "auditmind",
            },
            pem,
            algorithm="RS256",
            headers={"kid": _prod_kid(pem)},
        )
    return _mint_dev_token(subject, roles)


def _mint_dev_token(
    subject: str = DEV_AUDITOR_SUBJECT, roles: list[str] | None = None
) -> str:
    """Mints an RS256 bearer token equivalent to apps/web's mintDevToken(), for the same
    persona a browser session would use, so this script hits the exact same authorization
    checks a real user does."""
    now = datetime.now(tz=UTC)
    claims = {
        "sub": subject,
        "aud": DEV_AUDIENCE,
        "iss": DEV_ISSUER,
        "iat": now,
        "exp": now + timedelta(hours=8),
        "roles": roles or ["Auditor"],
        "tid": DEV_TENANT,
    }
    return jwt.encode(
        claims, DEV_PRIVATE_KEY_PKCS8, algorithm="RS256", headers={"kid": DEV_KID}
    )


def check_prerequisites(client: httpx.Client) -> None:
    try:
        response = client.get(f"{API_BASE_URL}/healthz", timeout=5)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        sys.exit(
            f"Cannot reach apps/api at {API_BASE_URL} ({exc}). Start the stack first: "
            "docker compose -f docker-compose.yml -f docker-compose.dev-auth.yml up -d "
            "postgres neo4j migrate api"
        )
    if _prod_mode():
        return
    try:
        jwks_response = httpx.get(f"{WEB_BASE_URL}/api/dev-auth/jwks.json", timeout=5)
        jwks_response.raise_for_status()
    except httpx.HTTPError as exc:
        sys.exit(
            f"Cannot reach the dev-auth JWKS endpoint on apps/web ({exc}). apps/api validates "
            "every bearer token against it, so `npm run dev` must be running in apps/web before "
            "this script's tokens will be accepted."
        )


def upload_documents(client: httpx.Client, headers: dict[str, str]) -> dict[str, str]:
    """Uploads every sample document and embeds it via the *async* embedding-job endpoint
    (202 + poll), not the synchronous one: the first embedding call in a freshly started
    API container downloads and loads the BGE-M3 model weights (no persistent model cache
    volume), which alone can take several minutes on a cold start, and the sync call
    would hold one request open for all of it. Returns {filename: document_id} for the
    documents this run uploaded (duplicates map to their original id too)."""
    documents_dir = SAMPLE_DATA_DIR / "documents"
    mime_types = {".txt": "text/plain", ".pdf": "application/pdf"}
    uploaded = 0
    document_ids: dict[str, str] = {}
    for path in sorted(documents_dir.iterdir()):
        mime_type = mime_types.get(path.suffix)
        if mime_type is None:
            continue
        with path.open("rb") as fh:
            response = client.post(
                f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/documents",
                headers=headers,
                files={"file": (path.name, fh, mime_type)},
                timeout=30,
            )
        response.raise_for_status()
        document = response.json()
        document_ids[path.name] = document["id"]
        if document.get("duplicate_of"):
            print(
                f"  {path.name}: already present (duplicate of {document['duplicate_of']})"
            )
            continue
        job_response = client.post(
            f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/documents/{document['id']}/embeddings/jobs",
            headers=headers,
            timeout=30,
        )
        job_response.raise_for_status()
        job_id = job_response.json()["job_id"]
        embedded = _poll_embedding_job(client, headers, document["id"], job_id)
        print(f"  {path.name}: uploaded, {embedded} chunks embedded")
        uploaded += 1
    print(f"Documents: {uploaded} newly uploaded and embedded.")
    return document_ids


def _poll_embedding_job(
    client: httpx.Client, headers: dict[str, str], document_id: str, job_id: str
) -> int:
    """Polls one embedding job to a terminal state. The first job in a fresh container
    can take several minutes while BGE-M3 loads; later jobs are fast."""
    deadline = time.time() + 600
    while True:
        response = client.get(
            f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/documents/{document_id}/embedding-jobs/{job_id}",
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        job = response.json()
        if job["status"] == "succeeded":
            return int(job["embedded_count"])
        if job["status"] == "failed":
            raise RuntimeError(
                f"Embedding job {job_id} for document {document_id} failed: {job['error']}"
            )
        if time.time() > deadline:
            raise RuntimeError(
                f"Embedding job {job_id} for document {document_id} did not finish in 10 minutes"
            )
        time.sleep(5)


def import_transactions(client: httpx.Client, headers: dict[str, str]) -> None:
    payload = json.loads((SAMPLE_DATA_DIR / "transactions.json").read_text())
    response = client.post(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/transactions",
        headers=headers,
        json=payload,
        timeout=60,
    )
    response.raise_for_status()
    print(f"Transactions: imported {len(payload['transactions'])} records.")


def run_analysis_pipeline(client: httpx.Client, headers: dict[str, str]) -> None:
    # Report generation is deliberately NOT one of these steps: a report only compiles
    # *confirmed* findings, and nothing is confirmed yet at this point. The report is
    # generated at the end of main(), after confirm_sample_finding() below.
    steps = [
        (
            "Vendor resolution",
            "POST",
            f"/v1/engagements/{ENGAGEMENT_ID}/knowledge-graph/resolve",
        ),
        ("Anomaly scan", "POST", f"/v1/engagements/{ENGAGEMENT_ID}/risk/scan"),
        ("Risk scoring", "POST", f"/v1/engagements/{ENGAGEMENT_ID}/risk/score"),
    ]
    for label, method, path in steps:
        response = client.request(
            method, f"{API_BASE_URL}{path}", headers=headers, timeout=60
        )
        response.raise_for_status()
        print(f"  {label}: {response.status_code} {response.json()}")


def confirm_sample_finding(client: httpx.Client, headers: dict[str, str]) -> None:
    """Turns the scan's planted Meridian duplicate payment into one confirmed finding —
    the human sign-off the whole product is built around — so the seeded demo's report
    actually contains something a real person can hand to a client. (Previously the seed
    generated its report before anything was confirmed, so the demo report was always
    empty.) The finding cites its evidence: the invoice chunk found by hybrid search."""
    anomalies = client.get(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/anomalies",
        headers=headers,
        timeout=30,
    )
    anomalies.raise_for_status()
    duplicate = next(
        (a for a in anomalies.json() if a["anomaly_type"] == "duplicate_payment"),
        None,
    )
    if duplicate is None:
        print("  No duplicate-payment anomaly found — skipping the sample finding.")
        return
    details = duplicate.get("details") or {}
    title = "Duplicate payment — Meridian Logistics INV-10461"
    already = client.get(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/findings", headers=headers, timeout=30
    )
    already.raise_for_status()
    if any(f["title"] == title for f in already.json()):
        print("  Sample finding already present - skipping (safe to re-run).")
        return
    finding = client.post(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/findings",
        headers=headers,
        json={
            "title": title,
            "description": (
                f"INV-10461 (${details.get('amount')}) repeats INV-10456 for the same "
                f"shipment and amount {details.get('days_apart')} days earlier. "
                "Confirm the duplicate before recovery."
            ),
            "severity": duplicate["severity"],
        },
        timeout=30,
    )
    finding.raise_for_status()
    finding_id = finding.json()["id"]
    # The evidence chunk comes from hybrid search (the chunks list endpoint exposes no
    # chunk ids); if search finds nothing, the finding is still confirmed without a
    # citation rather than failing the whole seed.
    search = client.get(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/search/hybrid",
        headers=headers,
        params={"q": "Meridian Logistics INV-10456", "limit": 5},
        timeout=120,
    )
    search.raise_for_status()
    results = search.json()
    if results:
        chunk = results[0]
        evidence = client.post(
            f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/findings/{finding_id}/evidence",
            headers=headers,
            json={"chunk_id": chunk["chunk_id"], "citation_text": chunk["text"][:280]},
            timeout=30,
        )
        evidence.raise_for_status()
        print(
            f"  Finding {finding_id}: evidence cited from chunk {chunk['chunk_id'][:8]}…"
        )
    else:
        print(
            "  Hybrid search returned no chunk — finding confirmed without a citation."
        )
    # Four-eyes: a finding's author cannot confirm it, so a second persona (the Fraud Analyst)
    # signs it off.
    reviewer = {
        "Authorization": f"Bearer {mint_dev_token('dev-fraud-analyst', ['FraudAnalyst'])}"
    }
    confirmed = client.post(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/findings/{finding_id}/confirm",
        headers=reviewer,
        timeout=30,
    )
    confirmed.raise_for_status()
    print(f"  Finding {finding_id}: confirmed (status {confirmed.json()['status']}).")


def generate_report(client: httpx.Client, headers: dict[str, str]) -> None:
    response = client.post(
        f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}/reports",
        headers=headers,
        timeout=60,
    )
    if response.status_code == 409:
        # Unsigned draft findings block report generation by design (human sign-off first).
        print(
            f"  Report not generated: {response.json().get('detail', 'unsigned findings remain')}"
        )
        return
    response.raise_for_status()
    report = response.json()
    print(
        f"  Report generation: v{report['version']} with "
        f"{len(report['finding_ids'])} confirmed finding(s)."
    )


def add_overview_dashboard_and_drafts(client: httpx.Client, headers: dict[str, str]) -> None:
    """Gives the demo a populated overview: one draft finding per other anomaly type the scan
    found (left as drafts — they still need a second person's sign-off) and a four-widget
    dashboard. Skipped when a dashboard already exists, so re-running the seed is harmless."""
    base = f"{API_BASE_URL}/v1/engagements/{ENGAGEMENT_ID}"
    existing = client.get(f"{base}/dashboards", headers=headers, timeout=30)
    existing.raise_for_status()
    if existing.json():
        print("  Overview dashboard already present - skipping.")
        return
    anomalies = client.get(f"{base}/anomalies", headers=headers, timeout=30)
    anomalies.raise_for_status()
    seen: set[str] = {"duplicate_payment"}
    for anomaly in anomalies.json():
        kind = anomaly["anomaly_type"]
        if kind in seen or len(seen) > 5:
            continue
        seen.add(kind)
        label = kind.replace("_", " ")
        client.post(
            f"{base}/findings",
            headers=headers,
            json={
                "title": f"{label.capitalize()} - requires review",
                "description": (
                    f"The anomaly scan flagged a {label} pattern "
                    f"(severity {anomaly['severity']}). Review the supporting transactions "
                    "and cite evidence before this finding is signed off."
                ),
                "severity": anomaly["severity"],
            },
            timeout=30,
        ).raise_for_status()
    widgets = [
        {"type": "trends", "title": "Activity by month"},
        {"type": "heatmap", "title": "Anomalies by type and severity"},
        {"type": "vendor_network", "title": "Busiest vendors"},
        {"type": "top_findings", "title": "Top findings"},
    ]
    client.post(
        f"{base}/dashboards",
        headers=headers,
        json={"name": "Engagement overview", "widgets": widgets},
        timeout=30,
    ).raise_for_status()
    print(f"  Added {len(seen) - 1} draft findings and the overview dashboard.")


def main() -> None:
    with httpx.Client() as client:
        check_prerequisites(client)
        headers = {"Authorization": f"Bearer {mint_dev_token()}"}

        print("Uploading and embedding sample documents...")
        upload_documents(client, headers)

        print("Importing sample transactions...")
        import_transactions(client, headers)

        print("Running the analysis pipeline (vendor resolution, scan, scoring)...")
        # A short pause lets the transaction import's own request settle before the scan reads
        # the full transaction set back out - the endpoints are synchronous, this just avoids
        # racing a fast local Postgres commit against the very next request.
        time.sleep(1)
        run_analysis_pipeline(client, headers)

        print(
            "Confirming one sample finding from the scan, then generating the report..."
        )
        confirm_sample_finding(client, headers)
        generate_report(client, headers)
        add_overview_dashboard_and_drafts(client, headers)

    print("Done. Sample data is seeded on engagement", ENGAGEMENT_ID)


if __name__ == "__main__":
    main()
