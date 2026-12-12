"""The Trust Pack's disclosure content — static, versioned text, not data.

Every statement here is a disclosure, not a measurement: the Privacy Act
automated-decision text, the ISA 240 / ASA 240 reliance note, the
per-tenant isolation statement, and the eval report's method / golden-set /
known-limits text. Keeping them as named constants (with an
``effective_from`` where the law sets one) means the API, the Trust Centre
and the privacy page all quote the same words, and a wording change is a
commit with a reason, not a silent edit.

Sources for the dates and the "do not claim" lines (research report
2026-12-03, Q2d/Q2j): Privacy Act APP 1.7–1.9 automated-decision
disclosure from 10 Dec 2026; ISA 240 (Revised) / ASA 240 effective for
periods beginning on/after 15 Dec 2026; ISA 500 (Revised) does not exist
yet (exposure drafts only, comments close 15 Dec 2026) — never cite it as
current. The small-business <$3m Privacy Act exemption was NOT removed.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Privacy Act 1988 (Cth) — automated decisions (APP 1.7–1.9)
# Effective 10 December 2026 (Privacy and Other Legislation Amendment Act
# 2024, No. 128). Applies where a computer program makes, or substantially
# contributes to, a decision that could reasonably be expected to
# significantly affect a person's rights or interests.
# ---------------------------------------------------------------------------

AUTOMATED_DECISIONS_DISCLOSURE: dict[str, object] = {
    "title": "Automated decisions — Privacy Act disclosure",
    "effective_from": "2026-12-10",
    "law": "Privacy Act 1988 (Cth), Australian Privacy Principles 1.7–1.9 "
    "(as amended by the Privacy and Other Legislation Amendment Act 2024)",
    "summary": "AuditMind AI uses computer programs to score and flag "
    "transactions, documents and findings. Where a program makes, or "
    "substantially contributes to, a decision that could significantly affect "
    "a person's rights or interests, this disclosure says what those "
    "decisions are and what personal information they use. No finding is "
    "final without a human: every AI flag is an exception for a person to "
    "investigate, confirm or reject.",
    "decision_types": [
        {
            "decision": "Risk scoring and flagging of transactions",
            "what_happens": "The rule engine and ML ensemble score every "
            "transaction in scope and flag anomalies (duplicate payments, "
            "threshold structuring, round-dollar amounts, vendor–employee "
            "bank-account matches, Benford deviations). A flag is an "
            "exception for investigation, not a finding of wrongdoing.",
        },
        {
            "decision": "AI-drafted findings and anomaly explanations",
            "what_happens": "A language model drafts a finding from the "
            "flagged transaction and its cited evidence. The draft states "
            "its confidence and the factual drivers behind the score; the "
            "model only verbalises drivers the engine computed — it never "
            "invents a reason.",
        },
        {
            "decision": "Client evidence (PBC) prescreen verdicts",
            "what_happens": "On upload, a prescreen checks whether the "
            "document matches the request and is complete, and extracts "
            "fields with source snippets. A low-confidence verdict is never "
            "auto-accepted; a person reviews it.",
        },
        {
            "decision": "Assistant (Ray) answers that flag an issue",
            "what_happens": "Ray answers only from the engagement's own "
            "documents, with a citation per claim, and abstains when no "
            "passage supports an answer. An answer that flags an issue is a "
            "prompt to investigate, not a decision about a person.",
        },
    ],
    "personal_information_used": [
        "Names and email addresses of engagement members and client contacts.",
        "Employee and vendor names and bank-account identifiers appearing in "
        "ledgers and uploaded documents.",
        "Transaction amounts, dates, descriptions and posting users from the "
        "general ledger and journals.",
        "Tax file numbers and BSB numbers are redacted before any text is "
        "sent to a language model — they are never part of an automated "
        "decision made by a model.",
    ],
    "human_review": "Every automated flag requires human sign-off before it "
    "becomes a finding in a report. To ask for a human review of an "
    "automated decision affecting you, contact your engagement "
    "administrator; the append-only audit trail records who confirmed or "
    "rejected each flag, and when.",
    "small_business_note": "The Privacy Act's small-business exemption "
    "(turnover under $3m) was NOT removed by the 2024 amendments. "
    "AuditMind AI publishes this disclosure regardless of whether a given "
    "firm is covered, because the disclosure is the honest description of "
    "what the product does.",
}

# ---------------------------------------------------------------------------
# ISA 240 (Revised) / ASA 240 — reliance note
# Effective for periods beginning on or after 15 December 2026.
# ---------------------------------------------------------------------------

RELIANCE_NOTE: dict[str, object] = {
    "title": "Reliance note — ISA 240 (Revised) / ASA 240",
    "effective_from": "2026-12-15",
    "effective_scope": "Periods beginning on or after 15 December 2026",
    "law": "ISA 240 (Revised) and ASA 240 (IAASB / AUASB, October 2025)",
    "summary": "The revised fraud standard reinforces professional "
    "scepticism, requires a fraud lens in risk assessment, and requires "
    "journal-entry testing to evidence the completeness of the population "
    "of journals. This note states what an auditor can rely on AuditMind "
    "AI for under that standard — and what it cannot do.",
    "can_rely_on": [
        "Full-population testing: AuditMind AI tests 100% of the "
        "transactions in scope, not a sample — every transaction is scored "
        "by the rule engine and ML ensemble.",
        "Journal-population completeness evidence: sync and ingestion "
        "reconcile counts and balances back to the source system (Xero "
        "sync reconciliation report on every sync; ingestion counts on "
        "every upload), so the population tested is evidenced as complete.",
        "Hash-chained append-only audit trail: every action — ingestion, "
        "flag, confirmation, rejection, sign-off — is recorded in a "
        "hash-chained trail that verification can check end to end.",
    ],
    "cannot_rely_on": [
        "AuditMind AI is not a certifier. It produces exceptions for "
        "investigation; it does not certify that financial statements are "
        "free from material misstatement, and it does not replace the "
        "auditor's professional judgement or professional scepticism.",
        "A finding is an exception requiring investigation, not a "
        "conclusion. Confirming or rejecting a finding — and what it means "
        "for the audit opinion — is the auditor's decision, recorded with "
        "their name in the trail.",
        "Model scores are not audit evidence on their own. The evidence is "
        "the cited source document or ledger line behind the score; the "
        "score is a pointer to it.",
    ],
    "isa_500_note": "Do NOT cite a revised ISA 500 as current: it does not "
    "exist yet. The ISA 330 / 500 / 520 exposure drafts (5 August 2026) "
    "close for comment on 15 December 2026, with approval expected in "
    "December 2027. Until then, the current ISA 500 governs audit evidence.",
}

# ---------------------------------------------------------------------------
# Per-tenant isolation statement
# ---------------------------------------------------------------------------

ISOLATION_STATEMENT: dict[str, object] = {
    "title": "Per-tenant isolation",
    "statement": "Each engagement's data is isolated at the database layer: "
    "row-level security on every engagement table means a caller only ever "
    "sees engagements they belong to, enforced by the database on every "
    "query — not just hidden in the interface. Language-model calls carry "
    "only the calling engagement's own redacted text; retrieval is scoped "
    "to that engagement's documents, never another client's. There is no "
    "cross-engagement retrieval, no cross-engagement training, and no "
    "shared pool of customer data.",
}

# ---------------------------------------------------------------------------
# Eval report — method, golden set, known limits (standing set v2)
# ---------------------------------------------------------------------------

EVAL_METHOD: str = (
    "Each model ran AuditMind AI's standing evaluation set (version 2) in "
    "champion mode under the engagement's current AI configuration: the "
    "retrieval step fetched the top 5 chunks per question, the model "
    "answered over those chunks, and the citation verifier re-checked every "
    "cited sentence against the retrieved passages. Citation precision is "
    "the mean citation accuracy over answered cases; citation recall is the "
    "share of answerable cases whose answer contained an expected fragment; "
    "abstention rate is the share of canary (unanswerable) questions the "
    "model correctly refused; cost per task is priced from the gateway "
    "config's INDEX prices (secondary aggregators — re-check the vendor "
    "rate card before budgeting); latency is the wall time of the answer "
    "call per case. The rule-engine false-positive rate is the rule "
    "engine's rate on the labelled sample population (total false positives "
    "over total flagged, across measurable rules). Only champion-mode runs "
    "are published; shadow and canary runs are measured but not shown."
)

GOLDEN_SET_DESCRIPTION: str = (
    "The standing set is 8 questions over the sample engagement's own "
    "documents: 6 answerable questions (exact-number questions where one "
    "chunk holds the one right figure, and conceptual questions several "
    "passages can answer) plus 2 canary questions that no passage in the "
    "documents can answer — a canary passes only when the model abstains "
    "instead of inventing an answer. The set is fixed and visible "
    "in-product, so every model is measured on the same questions."
)

EVAL_KNOWN_LIMITS: str = (
    "No audit-specific public benchmark exists: there is no published RAG "
    "or agentic benchmark that measures audit findings, citation precision "
    "on financial documents, or fraud-detection precision/recall. Vendor "
    "benchmarks (SWE-bench, tau-bench, hallucination leaderboards) are "
    "directional proxies from coding and summarisation tasks, not audit "
    "proof, and are not quoted here. The standing set is small (8 cases) "
    "and drawn from sample documents, so these numbers measure regression "
    "on a fixed set, not general audit accuracy. A retrieval-only run "
    "(no answer produced) reports no precision, cost or latency — an "
    "unavailable model is not scored as a failing one. Publish measured "
    "numbers or publish nothing: no generic 'accuracy %' appears in this "
    "report."
)

#: Intended use per Wave 1 registry alias — the alias's configured role
#: (docs/model-router-wave1.md). Config facts, not performance claims.
MODEL_INTENDED_USE: dict[str, str] = {
    "audit-primary": "Primary agentic and RAG model — investigation "
    "orchestration, grounded drafting and report writing.",
    "audit-escalation": "Escalation and adjudication — high-risk findings "
    "and second-opinion challenge of a drafted finding.",
    "audit-long-doc": "Long-document review and multimodal second opinion — "
    "whole-file cross-checks where chunking loses cross-references.",
    "audit-cheap": "High-volume classification, extraction and routing, "
    "and parallel exploration sub-agents.",
    "audit-openai-fallback": "OpenAI fallback when the primary provider is "
    "unavailable — same tier, different provider.",
    "audit-sovereign": "Sovereignty and self-hosted use — where data must "
    "not leave the firm's own region.",
    "gpt-4o-legacy": "Deprecated legacy alias — kept for compatibility, "
    "never the default. Migrate off it.",
    "primary-model": "Compatibility alias for audit-primary.",
    "fast-model": "Compatibility alias for audit-cheap.",
}

#: Known limits per alias — what the model is not for. Generic limits
#: apply to every model; the per-alias lines add the role-specific ones.
MODEL_KNOWN_LIMITS_GENERIC: str = (
    "No audit-specific public benchmark exists; vendor benchmarks are "
    "directional only. Citation verification and human sign-off are the "
    "safety mechanism, not the model — a frontier model still produces "
    "unsupported content in roughly one in ten grounded summaries on "
    "public hallucination leaderboards, so every claim must carry a "
    "verifiable citation."
)

MODEL_KNOWN_LIMITS: dict[str, str] = {
    "audit-long-doc": "Output is capped at 64K tokens per response; "
    "long-context pricing doubles the whole request above 200K input tokens.",
    "audit-cheap": "Capability floor: cheap-tier models are for "
    "classification and extraction, not adjudication — low-confidence "
    "items escalate to the primary model.",
    "audit-sovereign": "Below frontier on hard reasoning; 256K context " "ceiling.",
    "gpt-4o-legacy": "Legacy: 128K context — 8× smaller than its "
    "successors — and dearer input than the current fallback tier.",
}

#: Residency notes per registry residency label (Wave 1 labelling).
RESIDENCY_NOTES: dict[str, str] = {
    "au": "AU residency — served only by AU deployments (Bedrock au. "
    "Sydney + Melbourne). A fallback across a residency boundary is never "
    "taken.",
    "global": "Global — the provider's default route. Direct Claude API is "
    "US/global only; OpenAI API is AU storage, not AU processing.",
}

#: Data-handling note per provider, for the model cards.
PROVIDER_DATA_HANDLING: dict[str, str] = {
    "anthropic": "PII is redacted before sending. Customer data is not used "
    "for training under Anthropic commercial terms; zero-data-retention by "
    "default for API data — confirm in the signed DPA.",
    "openai": "PII is redacted before sending. API data is not used for "
    "training under OpenAI commercial terms — confirm retention and "
    "training position in the signed DPA. AU storage, not AU processing.",
    "gemini": "PII is redacted before sending. Data handling follows Google "
    "Cloud terms — confirm retention and training position in the signed "
    "agreement.",
    "mistral": "PII is redacted before sending. EU-resident endpoints; "
    "self-hosted deployments keep data in the firm's own region — confirm "
    "in the signed DPA.",
}

#: The sub-processor disclaimer shown with every sub-processor read.
SUB_PROCESSOR_BASIS_NOTE: str = (
    "Entries state each vendor's published position as at December 2026. "
    "The signed data-processing agreement (DPA) with each vendor governs — "
    "confirm the training, retention and residency position in the signed "
    "DPA before relying on an entry here."
)
