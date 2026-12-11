import Link from "next/link";
import { redirect } from "next/navigation";

import { ChevronsMark } from "@/components/Logo";
import { Reveal, StatCounter } from "@/components/Reveal";
import { getSessionPersona } from "@/server/session";

/**
 * Landing page copy. Every number below is a verified fact from the demo
 * workspace sample data or the project's own test suite — never a live-run
 * claim. (Kept module-private: Next's generated page types reject
 * non-default value exports from a page module.)
 */
const LANDING_HERO = {
  kicker: "Audit intelligence platform",
  title: "Every transaction tested. Every finding cited.",
  lede: "Every finding cited to the exact document. Nothing reported until a human signs it. Full-population evidence review, AI-assisted risk scoring, and fraud detection — with every finding traceable back to its source evidence and every AI draft signed off by a human before it counts.",
};

const LANDING_STATS = [
  {
    value: 100,
    fractionDigits: 0,
    suffix: "%",
    label: "of transactions tested — not a sample",
  },
  {
    value: 2321.7,
    fractionDigits: 2,
    prefix: "$",
    label: "duplicate payment a 30-item sample would have missed",
  },
  {
    // Unit tests passing across the API, agent and web suites, counted
    // at the last verified run (see tests/landing-databricks.test.tsx).
    value: 1631,
    fractionDigits: 0,
    label: "unit tests passing across API, agent and web",
  },
] as const;

const MERIDIAN_STORY = {
  vendor: "Meridian Logistics",
  firstInvoice: "INV-10456",
  firstDate: "9 February 2026",
  secondInvoice: "INV-10461",
  secondDate: "12 February 2026",
  amount: "$2,321.70",
  gapDays: "three days apart",
  documents: 18,
  transactions: 170,
};

const SECURITY_ITEMS = [
  {
    title: "Hash-chained audit trail",
    body: "Every action is chained to the one before it, so the trail cannot be rewritten without detection — and a second auditor can re-perform every finding from the trail alone.",
  },
  {
    title: "Four-eyes sign-off",
    body: "Nothing reaches a report until it is confirmed and signed. Ray proposes and drafts; a human confirms or rejects, every time.",
  },
  {
    title: "PII redaction",
    body: "Personal data is redacted before any AI sees it, so evidence can be searched and summarised without exposing the people in it.",
  },
  {
    title: "Guardrails",
    body: "Prompt-injection screening, per-tool allow-lists and spend limits sit between every agent and every tool — the agent cannot reach what it was not allowed.",
  },
  {
    title: "Kill-switch",
    body: "One switch stops new AI work instantly, across every engagement, when something looks wrong.",
  },
];

const TRANSPARENCY = [
  {
    title: "Standing evaluation",
    body: "Every model and prompt change is scored against a standing evaluation set — precision, recall and citation accuracy — and the numbers are shown in the product, not claimed in a brochure.",
  },
  {
    title: "Full agent traces",
    body: "Every investigation is a trace you can read: what the agent planned, which tools it called, what it ruled out, and where a human stepped in.",
  },
  {
    title: "Your choice of model",
    body: "Pick the model per task. The governed router falls back across providers when one is unavailable, and every call is logged with its cost.",
  },
  {
    title: "Guardrails you can see",
    body: "Injection screening, PII redaction, per-tool allow-lists and spend limits sit between every agent and every tool — and the kill-switch stops new AI work instantly.",
  },
];

const CAPABILITIES = [
  {
    title: "Full-population testing",
    body: "Every transaction is tested — not a sample. The fraud in the Meridian story below sat in two invoices a 30-item sample would never have drawn.",
  },
  {
    title: "Hybrid search + Ray",
    body: "Keyword and semantic search over every document, merged by rank fusion — and Ray, the assistant that answers only from retrieved chunks, with a citation to the exact document and chunk, or says it has no evidence.",
  },
  {
    title: "Rules + ML fraud ensemble",
    body: "Benford's law, duplicate and fuzzy-duplicate matching, threshold and round-dollar tests, split-transaction detection — plus an ML ensemble (Isolation Forest, cohort clustering, graph centrality) that explains every score in plain words.",
  },
  {
    title: "Knowledge graph",
    body: "Vendors, bank accounts, approvers and addresses resolved into one graph, so an investigation follows the money — including the tests the graph itself runs, like a vendor sharing a bank account with an employee.",
  },
  {
    title: "Human sign-off, always",
    body: "Ray proposes and drafts; a human confirms or rejects. Nothing reaches a report until it is confirmed and signed — four-eyes on every finding, with a kill-switch that stops new AI work instantly.",
  },
  {
    title: "Evidence-cited reports",
    body: "Reports are built from confirmed findings only, each one footnoted to its document, test run and model version — and a second auditor can re-perform every finding from the audit trail alone.",
  },
];

// Showcase row — the product's real workspaces, linking to the real app.
const SHOWCASE = [
  { title: "Risk", body: "Score every transaction.", href: "/engagements" },
  { title: "Fraud Detection", body: "Benford, duplicates, structuring.", href: "/engagements" },
  { title: "Knowledge Graph", body: "Follow the vendor network.", href: "/engagements" },
  { title: "Findings", body: "Evidence-cited, human-signed.", href: "/engagements" },
  { title: "Reports", body: "Confirmed findings only.", href: "/engagements" },
  { title: "Ray", body: "Ask, act, investigate.", href: "/engagements" },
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
    body: "Every Ray answer and every agent investigation is grounded in real evidence, with citations to exact source offsets — never a fabricated citation.",
    cta: "Sign in to meet Ray",
    href: "/login",
  },
];

const HOW_IT_WORKS = [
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
];

export default async function LandingPage() {
  const persona = await getSessionPersona();
  if (persona) redirect("/engagements");

  return (
    <div className="mx-auto max-w-5xl">
      {/* AuditMind hero — huge, centred, one idea, two pill CTAs. */}
      <section className="py-16 text-center sm:py-20">
        <div
          className="fade-in-up mx-auto flex h-14 w-14 items-center justify-center rounded-3xl border border-line-strong bg-paper text-brand"
          style={{ "--stagger": "0ms" } as React.CSSProperties}
        >
          <ChevronsMark size={28} />
        </div>
        <p className="fade-in-up kicker mt-6" style={{ "--stagger": "60ms" } as React.CSSProperties}>
          {LANDING_HERO.kicker}
        </p>
        <h1
          className="fade-in-up mx-auto mt-3 max-w-3xl text-5xl font-medium leading-[1.1] tracking-tight text-ink sm:text-6xl"
          style={{ "--stagger": "120ms" } as React.CSSProperties}
        >
          Every transaction tested.{" "}
          <span className="text-brand">Every finding cited.</span>
        </h1>
        <p
          className="lede fade-in-up mx-auto mt-5 max-w-[62ch] text-base sm:text-lg"
          style={{ "--stagger": "180ms" } as React.CSSProperties}
        >
          {LANDING_HERO.lede}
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
        <div
          className="beam-accent beam-divider fade-in-up mx-auto mt-12 max-w-2xl"
          style={{ "--stagger": "300ms" } as React.CSSProperties}
          aria-hidden="true"
        />
      </section>

      {/* Animated counter row — verified figures only, counting up on reveal. */}
      <Reveal>
        <section aria-label="AuditMind in numbers">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            {LANDING_STATS.map((s) => (
              <div key={s.label} className="card text-center">
                <div className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
                  <StatCounter
                    value={s.value}
                    fractionDigits={s.fractionDigits}
                    prefix={"prefix" in s ? s.prefix : ""}
                    suffix={"suffix" in s ? s.suffix : ""}
                    label={s.label}
                  />
                </div>
                <p className="muted mx-auto mt-2 max-w-[28ch]">{s.label}</p>
              </div>
            ))}
          </div>
          <p className="muted mt-3 text-center text-xs">
            Figures from the demo workspace sample data and the project&apos;s own test suite.
          </p>
        </section>
      </Reveal>

      {/* Showcase card row — the surfaces inside an engagement. The cards
          link to the engagements list (the app entry): there is no
          engagement to deep-link to from a public page, so the heading
          says so instead of pretending each card opens its surface. */}
      <Reveal>
        <section aria-label="Workspaces" className="mt-16">
          <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
            Inside your workspace
          </h2>
          <p className="lede mt-3">
            Sign in to open these surfaces in your engagement.
          </p>
          <div className="mt-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {SHOWCASE.map((c, i) => (
              <Link
                key={c.title}
                href={c.href}
                className="card fade-in-up !p-5 no-underline hover:-translate-y-0.5"
                style={{ "--stagger": `${i * 60}ms` } as React.CSSProperties}
              >
                <div className="font-medium text-ink">{c.title}</div>
                <p className="muted mt-1.5">{c.body}</p>
              </Link>
            ))}
          </div>
        </section>
      </Reveal>

      {/* The demo story — a real seeded scenario, with real numbers. */}
      <Reveal>
        <section className="mt-16">
          <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
            See it on real sample data
          </h2>
          <p className="lede mt-3">
            The demo workspace ships with {MERIDIAN_STORY.documents} documents and{" "}
            {MERIDIAN_STORY.transactions} transactions — including a planted duplicate payment,
            exactly the kind sampling misses.
          </p>
          <div className="card mt-8 !p-8">
            <p className="kicker">Demo story · {MERIDIAN_STORY.vendor}</p>
            <h3 className="mt-2 text-2xl font-medium tracking-tight text-ink">
              The same invoice, paid twice
            </h3>
            <p className="muted mt-3">
              {MERIDIAN_STORY.vendor} invoiced{" "}
              <span className="mono">{MERIDIAN_STORY.firstInvoice}</span> on{" "}
              {MERIDIAN_STORY.firstDate}, then invoiced the same shipment again as{" "}
              <span className="mono">{MERIDIAN_STORY.secondInvoice}</span> on{" "}
              {MERIDIAN_STORY.secondDate} —{" "}
              <strong className="text-ink">{MERIDIAN_STORY.amount}</strong> both times,{" "}
              {MERIDIAN_STORY.gapDays}. The duplicate rule flags the pair, the knowledge graph
              shows the vendor behind both payments, and the finding cites both invoices by
              document and chunk. A human confirms it before it ever reaches a report.
            </p>
            <Link href="/login" className="btn btn-primary mt-6 inline-flex px-5 py-2.5 text-sm">
              Try it with the demo account
            </Link>
          </div>
        </section>
      </Reveal>

      {/* Staggered capabilities grid. */}
      <Reveal>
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
                className={`card ${i % 3 === 1 ? "lg:translate-y-6" : "hover:-translate-y-0.5"}`}
              >
                <div className="text-lg font-medium text-ink">{c.title}</div>
                <p className="muted mt-2">{c.body}</p>
              </div>
            ))}
          </div>
        </section>
      </Reveal>

      {/* Security band — controls already built into the product. */}
      <Reveal>
        <section className="mt-16">
          <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
            Built so nothing slips through unseen
          </h2>
          <p className="lede mt-3">
            The controls auditors ask for first are already in the product — not a roadmap
            promise.
          </p>
          <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {SECURITY_ITEMS.map((item) => (
              <div key={item.title} className="card hover:-translate-y-0.5">
                <div className="text-lg font-medium text-ink">{item.title}</div>
                <p className="muted mt-2">{item.body}</p>
              </div>
            ))}
            <div className="card flex flex-col justify-between border-brand hover:-translate-y-0.5">
              <div>
                <div className="text-lg font-medium text-ink">See the controls in action</div>
                <p className="muted mt-2">
                  The demo workspace shows the audit trail, sign-off and guardrails on the same
                  sample data as the Meridian story.
                </p>
              </div>
              <Link
                href="/login"
                className="btn btn-primary mt-6 inline-flex self-start px-5 py-2.5 text-sm"
              >
                Try it with the demo account
              </Link>
            </div>
          </div>
        </section>
      </Reveal>

      {/* How it works — 3 steps, real flow, no invented claims. */}
      <Reveal>
        <section className="mt-16">
          <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
            How it works
          </h2>
          <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-3">
            {HOW_IT_WORKS.map((s) => (
              <div key={s.n} className="card hover:-translate-y-0.5">
                <div className="landing-step-num flex h-10 w-10 items-center justify-center rounded-full text-lg font-medium">
                  {s.n}
                </div>
                <div className="mt-4 text-lg font-medium text-ink">{s.title}</div>
                <p className="muted mt-2">{s.body}</p>
              </div>
            ))}
          </div>
        </section>
      </Reveal>

      {/* The AI shows its work — evaluation, traces, model choice and
          guardrails are part of the tool, not a plan or a promise. This
          section replaces the old one that sold plans: the product is in
          its first phase of creation, so the landing sells the tool itself. */}
      <Reveal>
        <section className="mt-16">
          <h2 className="text-3xl font-medium tracking-tight text-ink sm:text-4xl">
            The AI shows its work
          </h2>
          <p className="lede mt-3">
            Trust in an audit tool is earned in the open — every number below is measured in the
            product, and every agent step is visible while it happens.
          </p>
          <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2">
            {TRANSPARENCY.map((item) => (
              <div key={item.title} className="card hover:-translate-y-0.5">
                <div className="text-lg font-medium text-ink">{item.title}</div>
                <p className="muted mt-2">{item.body}</p>
              </div>
            ))}
          </div>
        </section>
      </Reveal>

      {/* Explore what's possible — large AuditMind cards. */}
      <Reveal>
        <section className="mt-16 grid grid-cols-1 gap-4 md:grid-cols-2">
          {EXPLORE.map((c) => (
            <div key={c.title} className="card !p-8 hover:-translate-y-0.5">
              <h3 className="text-2xl font-medium tracking-tight text-ink">{c.title}</h3>
              <p className="muted mt-3">{c.body}</p>
              <Link href={c.href} className="btn btn-primary mt-6 inline-flex px-5 py-2.5 text-sm">
                {c.cta}
              </Link>
            </div>
          ))}
        </section>
      </Reveal>
    </div>
  );
}
