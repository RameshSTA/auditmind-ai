# Selling Evidline — v1 go-to-market guide

This is a working plan, not a claim of traction. Everything here is a **hypothesis to test with the
first ten conversations**; prices and segments are starting points, not market data.

## 1. The one-line pitch

> Evidline tests **every** transaction instead of a sample, cites every finding to the exact source
> document, and refuses to put anything in a report until a second human has signed it.

Three things that are true in the product today and that clients feel in a demo:

| Promise | How it is enforced (not just marketed) |
|---|---|
| Whole population, not a sample | Anomaly scan + risk scoring run over every imported transaction (Benford, duplicates, split/threshold, round-dollar, graph centrality). |
| Every finding is cited | A finding can carry evidence chunks from the uploaded documents (the seeded Meridian finding cites its invoice); reports are built from confirmed findings only. |
| Human sign-off is mandatory | Four-eyes rule in the API: the author of a finding cannot confirm it; only a Fraud Analyst / Auditor / Compliance Manager role can. Audit trail is hash-chained. |

## 2. Who buys it (hypotheses to validate)

1. **Mid-tier audit & assurance firms (10–200 staff)** — want a defensible full-population test
   without building data science. *Buyer:* partner / head of audit quality. *Pain:* sampling risk,
   evidence hunting, review notes.
2. **Internal audit / finance-controls teams** in companies with high AP volume (logistics,
   facilities, construction). *Buyer:* Head of Internal Audit or CFO. *Pain:* duplicate payments,
   vendor fraud, split POs slipping past approval limits.
3. **Forensic / fraud-investigation boutiques** — engagement-based, need cited evidence and a clean
   chain of custody. *Buyer:* principal.

Start with segment 1 or 3: short sales cycles, one decision-maker, and the four-eyes + citation story
maps directly to their professional-standards worries.

## 3. Packaging and pricing (starting hypothesis)

Price per **engagement workspace**, because that is how audit work is budgeted — not per seat.

| Tier | For | Includes | Starting price idea |
|---|---|---|---|
| **Pilot** | First engagement, 30–45 days | 1 workspace, onboarding call, sample-data import help | Fixed fee, low enough to sign without procurement |
| **Practice** | Firms running several engagements | N workspaces, all analytics, reports, audit trail export | Monthly per active workspace |
| **Dedicated** | Regulated / data-residency clients | Single-tenant deployment in client's Azure, SSO, support SLA | Annual platform fee + support |

Do not publish prices until you have run 3–5 paid pilots and know your real cost of AI usage per
engagement (see §6).

## 4. The 20-minute demo (uses the seeded workspace)

Load the demo data first: `scripts/deploy/seed-demo.sh` (18 documents, 170 transactions, vendors,
risk scores, 5 findings, 1 confirmed, a report, an overview dashboard).

1. **Landing → sign in** (1 min). Say: "Nothing is reported until a human signs it."
2. **Dashboards → Engagement overview** (3 min). KPI strip: transactions tested, anomalies flagged,
   high/critical. "This is the whole population, not 30 items."
3. **Knowledge Graph → View network** on *Meridian Logistics* (4 min). Rotate the 3D graph; click
   the vendor; show its transactions and lineage. "Every payment traced to the vendor and document."
4. **Findings → the confirmed Meridian duplicate payment** (5 min). Show the cited evidence and the
   $2,321.70 duplicate. Try to confirm your *own* draft finding — show the four-eyes refusal.
5. **Reports** (3 min). Only confirmed findings appear.
6. **Governance → audit trail** (2 min). Hash-chained history of who did what.
7. **Search ⌘K** (1 min). Type a vendor name — findings, documents and vendors surface together.
8. **Close** (1 min): offer the pilot (§3).

**Do not demo Ray's AI answers** unless an `ANTHROPIC_API_KEY` is configured — without it Ray shows
"AI model not connected" (by design). Everything above works without it.

## 5. Objections and honest answers

| Objection | Answer |
|---|---|
| "Is the AI going to make audit decisions?" | No. AI drafts; a named human confirms. The system physically blocks self-approval. |
| "Where does our data go?" | Into the client's own deployment (single tenant on request). Row-level security isolates engagements. Model calls only happen if an API key is configured. |
| "Are you SOC 2 / ISO 27001?" | **Not yet.** Say so. Offer the security notes in `docs/DEPLOYMENT.md` and a security questionnaire walkthrough. Plan certification once there are paying clients. |
| "How accurate is the anomaly detection?" | It is rule- and statistics-based and explainable (each anomaly states why). Evaluation labels exist in `sample-data/`; treat accuracy claims as pilot-specific until measured on client data. |
| "Can it connect to Xero / QuickBooks / MYOB?" | Xero sync and scheduled-job connectors exist in the product; confirm the specific connector and permissions in the pilot scoping call. |

## 6. What must be true before charging money

- [ ] Deployed on a real domain with HTTPS (see `docs/DEPLOYMENT.md`) and a tested backup/restore.
- [ ] `ANTHROPIC_API_KEY` set and Ray/agents verified end to end; AI cost per engagement measured.
- [ ] Self-signup **off** (`SELF_SIGNUP_ENABLED=false`) and accounts created for the client deliberately.
- [ ] Terms of Use and Privacy Notice reviewed by a lawyer (the in-app `/privacy` and `/terms` pages were not written or reviewed by a lawyer).
- [ ] Trademark search for "Evidline" and the domain registered.
- [ ] Professional-indemnity position for an audit tool understood (it supports, it does not replace, the auditor's judgement).

## 7. First 30 days

| Week | Goal |
|---|---|
| 1 | Deploy v1 to a real URL. Record a 3-minute screen demo from the script above. |
| 2 | List 30 target firms/teams; message 10 people you can reach warmly with the one-line pitch. |
| 3 | Run 3–5 demos; log every objection verbatim in a doc. |
| 4 | Offer 1–2 paid pilots; agree success criteria *before* starting (e.g. "find duplicate payments in last 12 months of AP"). |

## 8. Claims you must not make (yet)

- Any named customer, case study, or savings figure — there are none.
- "Certified"/"compliant" with any standard — none has been audited.
- "Replaces sampling" as an *audit-standards* statement — say "tests the full population"; whether
  that satisfies a given standard is the auditor's call.
