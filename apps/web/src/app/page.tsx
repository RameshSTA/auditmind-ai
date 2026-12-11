import Link from "next/link";
import { redirect } from "next/navigation";

import {
  ArrowRight,
  Check,
  EyeOff,
  FileCheck2,
  Fingerprint,
  Link2,
  Network,
  Power,
  ScanSearch,
  Scale,
  ShieldCheck,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

import { Reveal, StatCounter } from "@/components/Reveal";
import { getSessionPersona } from "@/server/session";

/**
 * Landing page copy. Every number below is a verified fact from the demo
 * workspace sample data or the project's own test suite — never a live-run
 * claim. (Kept module-private: Next's generated page types reject
 * non-default value exports from a page module.)
 */
const LANDING_HERO = {
  pill: "Nothing is reported until a human signs it",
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
    value: 0,
    fractionDigits: 0,
    label: "findings reach a report without a human signature",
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

const SECURITY_ICONS: LucideIcon[] = [Link2, Scale, EyeOff, ShieldCheck, Power];
const CAPABILITY_ICONS: LucideIcon[] = [ScanSearch, Sparkles, Fingerprint, Network, Scale, FileCheck2];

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
    <div className="lp mx-auto max-w-6xl">
      {/* ───────── Hero ───────── */}
      <section className="lp-hero">
        <div className="lp-aurora" aria-hidden="true">
          <span className="lp-blob lp-blob-a" />
          <span className="lp-blob lp-blob-b" />
          <span className="lp-blob lp-blob-c" />
        </div>
        <div className="lp-grid" aria-hidden="true" />

        <div className="lp-hero-copy">
          <p className="lp-pill fade-in-up" style={{ "--stagger": "0ms" } as React.CSSProperties}>
            <span className="lp-pill-dot" aria-hidden="true" />
            {LANDING_HERO.pill}
          </p>
          <h1
            className="fade-in-up mt-6 text-4xl font-semibold leading-[1.05] tracking-tight text-white sm:text-6xl lg:text-7xl"
            style={{ "--stagger": "80ms" } as React.CSSProperties}
          >
            Every transaction tested.
            <br />
            <span className="lp-gradient-text">Every finding cited.</span>
          </h1>
          <p
            className="fade-in-up mx-auto mt-6 max-w-[60ch] text-base leading-relaxed text-slate-300 sm:text-lg"
            style={{ "--stagger": "160ms" } as React.CSSProperties}
          >
            {LANDING_HERO.lede}
          </p>
          <div
            className="fade-in-up mt-9 flex flex-wrap items-center justify-center gap-3"
            style={{ "--stagger": "240ms" } as React.CSSProperties}
          >
            <Link href="/login?intent=create" className="lp-btn lp-btn-solid">
              Create account
              <ArrowRight size={16} aria-hidden="true" />
            </Link>
            <Link href="/login" className="lp-btn lp-btn-ghost">
              Sign in
            </Link>
          </div>
        </div>

        {/* Product preview — the Meridian finding as the product shows it. */}
        <div
          className="lp-window fade-in-up"
          style={{ "--stagger": "340ms" } as React.CSSProperties}
          role="img"
          aria-label={`Preview of a finding: duplicate payment to ${MERIDIAN_STORY.vendor}, ${MERIDIAN_STORY.amount}, cited to two invoices and awaiting human sign-off`}
        >
          <div className="lp-window-bar" aria-hidden="true">
            <i /> <i /> <i />
            <span>Findings · Meridian Logistics</span>
          </div>
          <div className="lp-window-body" aria-hidden="true">
            <div className="lp-finding">
              <div className="lp-finding-head">
                <span className="lp-chip lp-chip-high">High</span>
                <span className="lp-finding-title">Duplicate payment — {MERIDIAN_STORY.vendor}</span>
                <span className="lp-amount">{MERIDIAN_STORY.amount}</span>
              </div>
              <p className="lp-finding-text">
                The same shipment was invoiced twice, {MERIDIAN_STORY.gapDays}. Flagged by the
                duplicate-payment rule and confirmed against the vendor graph.
              </p>
              <div className="lp-cites">
                <span className="lp-cite">
                  <FileCheck2 size={13} /> {MERIDIAN_STORY.firstInvoice}
                </span>
                <span className="lp-cite">
                  <FileCheck2 size={13} /> {MERIDIAN_STORY.secondInvoice}
                </span>
                <span className="lp-cite lp-cite-rule">
                  <ScanSearch size={13} /> Duplicate rule
                </span>
              </div>
              <div className="lp-steps">
                <div className="lp-step lp-step-done">
                  <Check size={12} /> Detected
                </div>
                <div className="lp-step-line" />
                <div className="lp-step lp-step-done">
                  <Check size={12} /> Cited
                </div>
                <div className="lp-step-line" />
                <div className="lp-step lp-step-wait">
                  <span className="lp-step-pulse" /> Awaiting human sign-off
                </div>
              </div>
              <span className="lp-scan" />
            </div>
          </div>
        </div>
      </section>

      {/* ───────── Numbers ───────── */}
      <Reveal>
        <section aria-label="Evidline in numbers" className="mt-14">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            {LANDING_STATS.map((s) => (
              <div key={s.label} className="lp-stat">
                <div className="stat-value text-4xl font-semibold tracking-tight text-ink sm:text-5xl">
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
        </section>
      </Reveal>

      {/* ───────── Capabilities ───────── */}
      <Reveal>
        <section className="mt-24">
          <p className="lp-eyebrow">Capabilities</p>
          <h2 className="lp-h2">What Evidline can do</h2>
          <p className="lede mt-3 max-w-[60ch]">
            Six capabilities, one engagement — built so AI can propose, retrieve, and draft, but
            never publish a finding on its own.
          </p>
          <div className="mt-10 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {CAPABILITIES.map((c, i) => {
              const Icon = CAPABILITY_ICONS[i] ?? Sparkles;
              return (
                <div key={c.title} className="lp-card">
                  <span className="lp-icon">
                    <Icon size={20} aria-hidden="true" />
                  </span>
                  <div className="mt-4 text-lg font-semibold text-ink">{c.title}</div>
                  <p className="muted mt-2">{c.body}</p>
                </div>
              );
            })}
          </div>
        </section>
      </Reveal>

      {/* ───────── Workspaces ───────── */}
      <Reveal>
        <section aria-label="Workspaces" className="mt-24">
          <p className="lp-eyebrow">The workspace</p>
          <h2 className="lp-h2">Inside your workspace</h2>
          <p className="lede mt-3">Sign in to open these surfaces in your engagement.</p>
          <div className="mt-8 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {SHOWCASE.map((c) => (
              <Link key={c.title} href={c.href} className="lp-tile">
                <div className="font-semibold text-ink">{c.title}</div>
                <p className="muted mt-1.5">{c.body}</p>
              </Link>
            ))}
          </div>
        </section>
      </Reveal>

      {/* ───────── Meridian story ───────── */}
      <Reveal>
        <section className="mt-24">
          <div className="lp-story">
            <div>
              <p className="lp-eyebrow !text-sky-300">Demo story · {MERIDIAN_STORY.vendor}</p>
              <h2 className="mt-2 text-3xl font-semibold tracking-tight text-white sm:text-4xl">
                See it on real sample data
              </h2>
              <p className="mt-3 max-w-[48ch] text-slate-300">
                The demo workspace ships with {MERIDIAN_STORY.documents} documents and{" "}
                {MERIDIAN_STORY.transactions} transactions — including a planted duplicate
                payment, exactly the kind sampling misses.
              </p>
              <Link href="/login" className="lp-btn lp-btn-solid mt-7 inline-flex">
                Try it with the demo account
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
            </div>
            <div className="lp-story-card">
              <h3 className="text-xl font-semibold text-white">The same invoice, paid twice</h3>
              <p className="mt-3 text-sm leading-relaxed text-slate-300">
                {MERIDIAN_STORY.vendor} invoiced{" "}
                <span className="mono text-sky-200">{MERIDIAN_STORY.firstInvoice}</span> on{" "}
                {MERIDIAN_STORY.firstDate}, then invoiced the same shipment again as{" "}
                <span className="mono text-sky-200">{MERIDIAN_STORY.secondInvoice}</span> on{" "}
                {MERIDIAN_STORY.secondDate} —{" "}
                <strong className="text-white">{MERIDIAN_STORY.amount}</strong> both times,{" "}
                {MERIDIAN_STORY.gapDays}. The duplicate rule flags the pair, the knowledge graph
                shows the vendor behind both payments, and the finding cites both invoices by
                document and chunk. A human confirms it before it ever reaches a report.
              </p>
            </div>
          </div>
        </section>
      </Reveal>

      {/* ───────── How it works ───────── */}
      <Reveal>
        <section className="mt-24">
          <p className="lp-eyebrow">Process</p>
          <h2 className="lp-h2">How it works</h2>
          <div className="lp-timeline mt-10 grid grid-cols-1 gap-4 sm:grid-cols-3">
            {HOW_IT_WORKS.map((s) => (
              <div key={s.n} className="lp-card">
                <div className="lp-num">{s.n}</div>
                <div className="mt-4 text-lg font-semibold text-ink">{s.title}</div>
                <p className="muted mt-2">{s.body}</p>
              </div>
            ))}
          </div>
        </section>
      </Reveal>

      {/* ───────── Security ───────── */}
      <Reveal>
        <section className="mt-24">
          <p className="lp-eyebrow">Trust &amp; control</p>
          <h2 className="lp-h2">Built so nothing slips through unseen</h2>
          <p className="lede mt-3 max-w-[60ch]">
            The controls auditors ask for first are already in the product — not a roadmap
            promise.
          </p>
          <div className="mt-10 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {SECURITY_ITEMS.map((item, i) => {
              const Icon = SECURITY_ICONS[i] ?? ShieldCheck;
              return (
                <div key={item.title} className="lp-card">
                  <span className="lp-icon">
                    <Icon size={20} aria-hidden="true" />
                  </span>
                  <div className="mt-4 text-lg font-semibold text-ink">{item.title}</div>
                  <p className="muted mt-2">{item.body}</p>
                </div>
              );
            })}
            <div className="lp-card lp-card-accent flex flex-col justify-between">
              <div>
                <div className="text-lg font-semibold text-ink">See the controls in action</div>
                <p className="muted mt-2">
                  The demo workspace shows the audit trail, sign-off and guardrails on the same
                  sample data as the Meridian story.
                </p>
              </div>
              <Link href="/login" className="lp-btn lp-btn-brand mt-6 self-start">
                Try it with the demo account
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
            </div>
          </div>
        </section>
      </Reveal>

      {/* ───────── The AI shows its work ───────── */}
      <Reveal>
        <section className="mt-24">
          <p className="lp-eyebrow">Transparency</p>
          <h2 className="lp-h2">The AI shows its work</h2>
          <p className="lede mt-3 max-w-[60ch]">
            Trust in an audit tool is earned in the open — every number below is measured in the
            product, and every agent step is visible while it happens.
          </p>
          <div className="mt-10 grid grid-cols-1 gap-4 sm:grid-cols-2">
            {TRANSPARENCY.map((item) => (
              <div key={item.title} className="lp-card">
                <div className="text-lg font-semibold text-ink">{item.title}</div>
                <p className="muted mt-2">{item.body}</p>
              </div>
            ))}
          </div>
        </section>
      </Reveal>

      {/* ───────── Closing call to action ───────── */}
      <Reveal>
        <section className="lp-cta mt-24">
          <div className="lp-aurora" aria-hidden="true">
            <span className="lp-blob lp-blob-a" />
            <span className="lp-blob lp-blob-b" />
          </div>
          <h2 className="relative text-3xl font-semibold tracking-tight text-white sm:text-5xl">
            Findings you can stand behind.
          </h2>
          <p className="relative mx-auto mt-4 max-w-[52ch] text-slate-300">
            Upload evidence, run a risk scan, and draft your first evidence-cited finding — all
            inside one engagement, with a human sign-off at every step.
          </p>
          <div className="relative mt-8 flex flex-wrap items-center justify-center gap-3">
            <Link href="/login?intent=create" className="lp-btn lp-btn-solid">
              Create account
              <ArrowRight size={16} aria-hidden="true" />
            </Link>
            <Link href="/login" className="lp-btn lp-btn-ghost">
              Sign in to meet Ray
            </Link>
          </div>
        </section>
      </Reveal>
    </div>
  );
}
