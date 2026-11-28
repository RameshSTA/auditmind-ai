import Link from "next/link";
import { redirect } from "next/navigation";

import { Sparkle } from "@/components/Logo";
import { getSessionPersona } from "@/server/session";

const CAPABILITIES = [
  {
    title: "Evidence search",
    body: "Keyword and semantic search across every document in an engagement, with every result citing its source chunk.",
  },
  {
    title: "Risk & fraud detection",
    body: "Rule-based anomaly detection plus a machine-learning ensemble (Isolation Forest, cohort clustering, graph centrality) scores every transaction, with a full explainability breakdown behind each score.",
  },
  {
    title: "Knowledge graph",
    body: "Vendor relationships and payment networks resolved from transaction data, so a fraud investigation can follow the money, not just a spreadsheet row.",
  },
  {
    title: "AI Copilot",
    body: "An agentic assistant that drafts findings from real evidence — every draft stops at a human-in-the-loop checkpoint before anything is published.",
  },
  {
    title: "Findings & reporting",
    body: "Every finding passes a mandatory human sign-off gate before it can appear in a report. Reports are immutable and versioned.",
  },
  {
    title: "Access control built in",
    body: "Role-based permissions and database-level row security mean an engagement's data is only ever visible to people on that engagement — enforced on every request, not just in the UI.",
  },
];

export default async function LandingPage() {
  const persona = await getSessionPersona();
  if (persona) redirect("/engagements");

  return (
    <div className="mx-auto max-w-[880px]">
      <section className="py-12 text-center sm:py-20">
        <div className="fade-in-up flex justify-center" style={{ "--stagger": "0ms" } as React.CSSProperties}>
          <Sparkle size={44} />
        </div>
        <h1
          className="hero-greeting fade-in-up mt-6"
          style={{ "--stagger": "80ms" } as React.CSSProperties}
        >
          <span className="ai-gradient-text">Audit every transaction.</span>
          <br />
          <span className="text-ink">Sign off on every finding.</span>
        </h1>
        <p
          className="fade-in-up mx-auto mt-5 max-w-[58ch] text-[17px] text-ink-secondary"
          style={{ "--stagger": "160ms" } as React.CSSProperties}
        >
          AuditMind is an agentic audit platform: full-population evidence review, AI-assisted risk
          scoring and fraud detection — with every finding cited to its source and approved by a
          human before it counts.
        </p>
        <div
          className="fade-in-up mt-8 flex items-center justify-center gap-3"
          style={{ "--stagger": "240ms" } as React.CSSProperties}
        >
          <Link href="/login?intent=create" className="btn btn-primary h-12 px-7 text-[15px] hover:no-underline">
            Get started
          </Link>
          <Link href="/login" className="btn h-12 px-7 text-[15px] hover:no-underline">
            Sign in
          </Link>
        </div>
      </section>

      <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {CAPABILITIES.map((c, i) => (
          <div
            key={c.title}
            className="card fade-in-up"
            style={{ "--stagger": `${300 + i * 60}ms` } as React.CSSProperties}
          >
            <div className="text-[16px] font-medium">{c.title}</div>
            <p className="muted mt-2">{c.body}</p>
          </div>
        ))}
      </section>
    </div>
  );
}
