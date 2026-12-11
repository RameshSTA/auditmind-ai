import Link from "next/link";

/**
 * Terms of Use — a plain-language summary of the terms for using AuditMind AI.
 * Every statement here describes behaviour that is true of this product: AI
 * proposes, humans decide; findings need confirmation before they reach a
 * report. It is a product summary, not legal advice, and it says so.
 */
export default function TermsPage() {
  return (
    <div className="mx-auto max-w-3xl">
      <p className="kicker">AuditMind AI</p>
      <h1 className="mt-1 mb-1">Terms of Use</h1>
      <p className="lede mb-6">Last updated 3 December 2026. This is a plain-language summary —
        not legal advice.</p>
      <div className="card grid gap-4">
        <section>
          <h2 className="text-lg">What AuditMind AI is</h2>
          <p className="muted mt-1">
            A tool that assists professional judgement. It tests transactions, retrieves evidence,
            and drafts findings — it does not audit, certify, or give an opinion on your behalf.
          </p>
        </section>
        <section>
          <h2 className="text-lg">Humans decide</h2>
          <p className="muted mt-1">
            Every finding needs a human to confirm or reject it before it can appear in a report,
            and reports are built from confirmed findings only. You are responsible for the
            professional judgement applied to anything AuditMind AI drafts.
          </p>
        </section>
        <section>
          <h2 className="text-lg">Your responsibilities</h2>
          <p className="muted mt-1">
            Use the product only for engagements you are authorised to work on, keep your
            credentials private, and do not upload data you have no right to process. Do not use
            AuditMind AI to misrepresent work you did not do.
          </p>
        </section>
        <section>
          <h2 className="text-lg">Availability</h2>
          <p className="muted mt-1">
            This deployment is provided as-is for evaluation and audit work. Features may change
            as the product develops; the audit trail is append-only and is never rewritten.
          </p>
        </section>
        <p className="muted">
          Questions about these terms? Contact your engagement administrator, or{" "}
          <Link href="/">return to AuditMind AI</Link>.
        </p>
      </div>
    </div>
  );
}
