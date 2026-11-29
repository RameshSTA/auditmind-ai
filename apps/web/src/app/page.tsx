import Link from "next/link";
import { redirect } from "next/navigation";

import { LogoMark } from "@/components/Logo";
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

// Showcase row — the product's real workspaces, linking to the real app.
const SHOWCASE = [
  { title: "Risk", body: "Score every transaction.", href: "/engagements" },
  { title: "Fraud Detection", body: "Benford, duplicates, structuring.", href: "/engagements" },
  { title: "Knowledge Graph", body: "Follow the vendor network.", href: "/engagements" },
  { title: "Findings", body: "Evidence-cited, human-signed.", href: "/engagements" },
  { title: "Reports", body: "Confirmed findings only.", href: "/engagements" },
  { title: "AI Copilot", body: "Ask, act, investigate.", href: "/engagements" },
];

const EXPLORE = [
  {
    title: "Explore what's possible",
    body: "Upload evidence, run a risk scan, and draft your first evidence-cited finding — all inside one engagement, with a human sign-off at every step.",
    cta: "Open your workspace",
    href: "/engagements",
  },
  {
    title: "AI that shows its work",
    body: "Every Copilot answer and every agent investigation is grounded in real evidence, with citations to exact source offsets — never a fabricated citation.",
    cta: "Meet the AI Copilot",
    href: "/login",
  },
];

export default async function LandingPage() {
  const persona = await getSessionPersona();
  if (persona) redirect("/engagements");

  return (
    <div className="mx-auto max-w-5xl">
      {/* Google AI hero — huge, centred, one idea, two pill CTAs. */}
      <section className="py-16 text-center sm:py-20">
        <div
          className="fade-in-up mx-auto flex h-14 w-14 items-center justify-center rounded-3xl border border-line-strong bg-paper text-brand"
          style={{ "--stagger": "0ms" } as React.CSSProperties}
        >
          <LogoMark size={28} />
        </div>
        <p className="fade-in-up kicker mt-6" style={{ "--stagger": "60ms" } as React.CSSProperties}>
          Audit intelligence platform
        </p>
        <h1
          className="fade-in-up mx-auto mt-3 max-w-3xl text-5xl font-medium leading-[1.1] tracking-tight text-ink sm:text-6xl"
          style={{ "--stagger": "120ms" } as React.CSSProperties}
        >
          Audit intelligence, <span className="text-brand">made for everyone</span>
        </h1>
        <p
          className="lede fade-in-up mx-auto mt-5 max-w-[62ch] text-base sm:text-lg"
          style={{ "--stagger": "180ms" } as React.CSSProperties}
        >
          Full-population evidence review, AI-assisted risk scoring, and fraud detection — with
          every finding traceable back to its source evidence and every AI draft signed off by a
          human before it counts.
        </p>
        <div
          className="fade-in-up mt-8 flex flex-wrap items-center justify-center gap-3"
          style={{ "--stagger": "240ms" } as React.CSSProperties}
        >
          <Link href="/login?intent=create" className="btn btn-primary px-6 py-2.5 text-sm">
            Create account
          </Link>
          <Link href="/login" className="btn px-6 py-2.5 text-sm">
            Sign in
          </Link>
        </div>
      </section>

      {/* Showcase card row — Google AI scrolling showcase, real workspaces. */}
      <section aria-label="Workspaces" className="mt-2">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          {SHOWCASE.map((c, i) => (
            <Link
              key={c.title}
              href={c.href}
              className="card fade-in-up !p-5 no-underline"
              style={{ "--stagger": `${300 + i * 60}ms` } as React.CSSProperties}
            >
              <div className="font-medium text-ink">{c.title}</div>
              <p className="muted mt-1.5">{c.body}</p>
            </Link>
          ))}
        </div>
      </section>

      {/* Staggered capabilities grid. */}
      <section className="mt-16">
        <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
          What AuditMind AI can do
        </h2>
        <p className="lede mt-3">
          Six capabilities, one engagement — built so AI can propose, retrieve, and draft, but
          never publish a finding on its own.
        </p>
        <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {CAPABILITIES.map((c, i) => (
            <div
              key={c.title}
              className={`card fade-in-up ${i % 3 === 1 ? "lg:translate-y-6" : ""}`}
              style={{ "--stagger": `${i * 60}ms` } as React.CSSProperties}
            >
              <div className="text-lg font-medium text-ink">{c.title}</div>
              <p className="muted mt-2">{c.body}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Explore what's possible — large Google AI cards. */}
      <section className="mt-16 grid grid-cols-1 gap-4 md:grid-cols-2">
        {EXPLORE.map((c) => (
          <div key={c.title} className="card !p-8">
            <h3 className="text-2xl font-medium tracking-tight text-ink">{c.title}</h3>
            <p className="muted mt-3">{c.body}</p>
            <Link href={c.href} className="btn btn-primary mt-6 inline-flex px-5 py-2.5 text-sm">
              {c.cta}
            </Link>
          </div>
        ))}
      </section>

      {/* How it works — 3 steps, real flow, no invented claims. */}
      <section className="mt-16">
        <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
          How it works
        </h2>
        <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-3">
          {[
            {
              n: "1",
              title: "Upload evidence",
              body: "Documents are deduplicated, parsed, and chunked — then made searchable by keyword and by meaning.",
            },
            {
              n: "2",
              title: "Score the risk",
              body: "Forensic rules and the ML ensemble score every transaction, and the knowledge graph resolves who the vendors really are.",
            },
            {
              n: "3",
              title: "Sign off, then report",
              body: "Findings are drafted with evidence citations and confirmed or rejected by a human. Reports use confirmed findings only.",
            },
          ].map((s) => (
            <div key={s.n} className="card">
              <div className="flex h-10 w-10 items-center justify-center rounded-full bg-[#e8f0fe] text-lg font-medium text-brand">
                {s.n}
              </div>
              <div className="mt-4 text-lg font-medium text-ink">{s.title}</div>
              <p className="muted mt-2">{s.body}</p>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
