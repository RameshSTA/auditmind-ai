import Link from "next/link";

/**
 * Privacy Notice — a plain-language summary of how AuditMind AI handles data.
 * Every statement here describes behaviour that is true of this codebase:
 * engagement-scoped row-level security, no training on customer data, PII
 * redaction before LLM calls, human sign-off. It is a product summary, not
 * legal advice, and it says so.
 */
export default function PrivacyPage() {
  return (
    <div className="mx-auto max-w-3xl">
      <p className="kicker">AuditMind AI</p>
      <h1 className="mt-1 mb-1">Privacy Notice</h1>
      <p className="lede mb-6">Last updated 3 December 2026. This is a plain-language summary of
        how this product handles your data — not legal advice.</p>
      <div className="card grid gap-4">
        <section>
          <h2 className="text-lg">What we store</h2>
          <p className="muted mt-1">
            The documents you upload, the findings and reports your team produces, and the
            append-only audit trail of who did what. Accounts hold only a name, an email address,
            and a password hash.
          </p>
        </section>
        <section>
          <h2 className="text-lg">Who can see it</h2>
          <p className="muted mt-1">
            Only people on the same engagement. Access is enforced by database row-level security
            on every request — not just hidden in the interface — and every access is written to
            the audit trail.
          </p>
        </section>
        <section>
          <h2 className="text-lg">AI and your data</h2>
          <p className="muted mt-1">
            The assistant (Ray) answers only from the documents in your engagement, with a
            citation for every claim. Personal information is redacted before anything is sent
            to a language model, and your documents are never used to train a model.
          </p>
        </section>
        <section>
          <h2 className="text-lg">How long it is kept</h2>
          <p className="muted mt-1">
            Engagement data is kept for as long as the engagement exists, and the audit trail can
            be retained for up to seven years. Ask your engagement administrator about deletion
            for a closed engagement.
          </p>
        </section>
        <section>
          <h2 className="text-lg">Automated decisions</h2>
          <p className="muted mt-1">
            From 10 December 2026 the Privacy Act requires us to disclose the automated decisions
            this product makes. AuditMind AI scores and flags transactions, drafts findings from
            flagged items, prescreens uploaded evidence, and answers questions from your documents
            — using names, email addresses and ledger identifiers, with tax file numbers and BSB
            numbers redacted before anything reaches a language model. No flag is final without a
            human: every AI flag is an exception for a person to investigate, confirm or reject.
            The full disclosure, including how to ask for a human review, is in the{" "}
            <Link href="/trust-centre">Trust Centre</Link>.
          </p>
        </section>
        <p className="muted">
          Questions about this notice? Contact your engagement administrator, or{" "}
          <Link href="/">return to AuditMind AI</Link>.
        </p>
      </div>
    </div>
  );
}
