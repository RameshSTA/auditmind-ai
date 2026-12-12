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
import { Tilt } from "@/components/Tilt";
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
    <div className="lp2">
      {/* ───────── Hero ───────── */}
      <section className="lp2-bleed lp2-hero">
        <div className="lp2-wrap lp2-hero-grid">
          <div>
            <p className="lp2-pill fade-in-up" style={{ "--stagger": "0ms" } as React.CSSProperties}>
              <span className="lp2-dot" aria-hidden="true" />
              {LANDING_HERO.pill}
            </p>
            <h1
              className="lp2-h1 fade-in-up"
              style={{ "--stagger": "70ms" } as React.CSSProperties}
            >
              Every transaction tested.
              <br />
              <span>Every finding cited.</span>
            </h1>
            <p className="lp2-lede fade-in-up" style={{ "--stagger": "140ms" } as React.CSSProperties}>
              {LANDING_HERO.lede}
            </p>
            <div
              className="lp2-cta-row fade-in-up"
              style={{ "--stagger": "210ms" } as React.CSSProperties}
            >
              <Link href="/login?intent=create" className="lp2-btn lp2-btn-dark">
                Create account
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
              <Link href="/login" className="lp2-btn lp2-btn-line">
                Sign in
              </Link>
            </div>
          </div>

          <div className="fade-in-up" style={{ "--stagger": "260ms" } as React.CSSProperties}>
            <Tilt>
              <div className="lp2-float lp2-float-a" aria-hidden="true">
                <ShieldCheck size={16} /> Four-eyes enforced
              </div>
              <div className="lp2-float lp2-float-b" aria-hidden="true">
                <span className="lp2-float-amount">{MERIDIAN_STORY.amount}</span> recoverable
              </div>
              <div className="lp2-float lp2-float-c" aria-hidden="true">
                <Link2 size={15} /> 2 sources cited
              </div>
              <div
                className="lp2-product"
                role="img"
                aria-label={`Preview of a finding: duplicate payment to ${MERIDIAN_STORY.vendor}, ${MERIDIAN_STORY.amount}, cited to two invoices and awaiting human sign-off`}
              >
                <div className="lp2-product-bar" aria-hidden="true">
                  <i /> <i /> <i />
                  <span>Findings · {MERIDIAN_STORY.vendor}</span>
                </div>
                <div className="lp2-product-body" aria-hidden="true">
                  <div className="lp2-row-head">
                    <span className="lp2-chip lp2-chip-high">High</span>
                    <span className="lp2-row-title">Duplicate payment</span>
                    <span className="lp2-amount">{MERIDIAN_STORY.amount}</span>
                  </div>
                  <p className="lp2-row-text">
                    The same shipment was invoiced twice, {MERIDIAN_STORY.gapDays}. Flagged by the
                    duplicate-payment rule and confirmed against the vendor graph.
                  </p>
                  <div className="lp2-cites">
                    <span className="lp2-cite">
                      <FileCheck2 size={13} /> {MERIDIAN_STORY.firstInvoice}
                    </span>
                    <span className="lp2-cite">
                      <FileCheck2 size={13} /> {MERIDIAN_STORY.secondInvoice}
                    </span>
                    <span className="lp2-cite lp2-cite-rule">
                      <ScanSearch size={13} /> Duplicate rule
                    </span>
                  </div>
                  <div className="lp2-steps">
                    <span className="lp2-step lp2-step-done">
                      <Check size={12} /> Detected
                    </span>
                    <span className="lp2-step-line" />
                    <span className="lp2-step lp2-step-done">
                      <Check size={12} /> Cited
                    </span>
                    <span className="lp2-step-line" />
                    <span className="lp2-step lp2-step-wait">
                      <span className="lp2-step-pulse" /> Awaiting sign-off
                    </span>
                  </div>
                </div>
              </div>
            </Tilt>
          </div>
        </div>
      </section>

      {/* ───────── Numbers ───────── */}
      <Reveal>
        <section aria-label="Evidline in numbers" className="lp2-wrap lp2-stats">
          {LANDING_STATS.map((s) => (
            <div key={s.label} className="lp2-stat">
              <div className="lp2-stat-num">
                <StatCounter
                  value={s.value}
                  fractionDigits={s.fractionDigits}
                  prefix={"prefix" in s ? s.prefix : ""}
                  suffix={"suffix" in s ? s.suffix : ""}
                  label={s.label}
                />
              </div>
              <p>{s.label}</p>
            </div>
          ))}
        </section>
      </Reveal>

      {/* ───────── Product: three alternating feature rows ───────── */}
      <section id="product" className="lp2-wrap lp2-section">
        <p className="lp2-eyebrow">Product</p>
        <h2 className="lp2-h2">What Evidline can do</h2>
        <p className="lp2-sub">
          Six capabilities, one engagement — built so AI can propose, retrieve, and draft, but
          never publish a finding on its own.
        </p>

        <Reveal>
          <div className="lp2-feature">
            <div>
              <h3>Full-population testing</h3>
              <p>{CAPABILITIES[0]?.body}</p>
            </div>
            <div className="lp2-visual" aria-hidden="true">
              {["Benford's law", "Duplicate payments", "Split transactions", "Round-dollar amounts"].map(
                (t, i) => (
                  <div key={t} className="lp2-test">
                    <span>{t}</span>
                    <span className="lp2-bar">
                      <i style={{ width: `${[72, 100, 58, 84][i]}%` }} />
                    </span>
                    <Check size={14} />
                  </div>
                ),
              )}
            </div>
          </div>
        </Reveal>
        <Reveal>
          <div className="lp2-feature lp2-feature-flip">
            <div>
              <h3>Evidence-cited findings</h3>
              <p>{CAPABILITIES[5]?.body}</p>
            </div>
            <div className="lp2-visual" aria-hidden="true">
              <div className="lp2-quote">
                “Invoice {MERIDIAN_STORY.secondInvoice} repeats {MERIDIAN_STORY.firstInvoice} for the
                same shipment.”
              </div>
              <div className="lp2-cites">
                <span className="lp2-cite">
                  <FileCheck2 size={13} /> {MERIDIAN_STORY.firstInvoice}
                </span>
                <span className="lp2-cite">
                  <FileCheck2 size={13} /> {MERIDIAN_STORY.secondInvoice}
                </span>
              </div>
            </div>
          </div>
        </Reveal>
        <Reveal>
          <div className="lp2-feature">
            <div>
              <h3>Human sign-off, always</h3>
              <p>{CAPABILITIES[4]?.body}</p>
            </div>
            <div className="lp2-visual" aria-hidden="true">
              {[
                ["Ray drafts the finding", true],
                ["Second auditor reviews", true],
                ["Confirmed and signed", false],
              ].map(([label, done]) => (
                <div key={String(label)} className="lp2-approve">
                  <span className={done ? "lp2-tick" : "lp2-tick lp2-tick-wait"}>
                    {done ? <Check size={13} /> : null}
                  </span>
                  {label}
                </div>
              ))}
            </div>
          </div>
        </Reveal>

        <Reveal>
          <div className="lp2-grid3">
            {[0, 1, 2, 3].map((i) => {
              const c = CAPABILITIES[[1, 2, 3, 0][i] as number];
              const Icon = CAPABILITY_ICONS[[1, 2, 3, 0][i] as number] ?? Sparkles;
              return c ? (
                <div key={c.title} className="lp2-card">
                  <span className="lp2-icon">
                    <Icon size={20} aria-hidden="true" />
                  </span>
                  <h3>{c.title}</h3>
                  <p>{c.body}</p>
                </div>
              ) : null;
            })}
          </div>
        </Reveal>
      </section>

      {/* ───────── Workspace tiles ───────── */}
      <Reveal>
        <section aria-label="Workspaces" className="lp2-wrap lp2-section">
          <p className="lp2-eyebrow">The workspace</p>
          <h2 className="lp2-h2">Inside your workspace</h2>
          <p className="lp2-sub">Sign in to open these surfaces in your engagement.</p>
          <div className="lp2-tiles">
            {SHOWCASE.map((c) => (
              <Link key={c.title} href={c.href} className="lp2-tile">
                <strong>{c.title}</strong>
                <span>{c.body}</span>
              </Link>
            ))}
          </div>
        </section>
      </Reveal>

      {/* ───────── Dark story band ───────── */}
      <section className="lp2-bleed lp2-dark">
        <Reveal>
          <div className="lp2-wrap lp2-story">
            <div>
              <p className="lp2-eyebrow lp2-eyebrow-light">Demo story · {MERIDIAN_STORY.vendor}</p>
              <h2 className="lp2-h2 lp2-h2-light">See it on real sample data</h2>
              <p className="lp2-sub lp2-sub-light">
                The demo workspace ships with {MERIDIAN_STORY.documents} documents and{" "}
                {MERIDIAN_STORY.transactions} transactions — including a planted duplicate payment,
                exactly the kind sampling misses.
              </p>
              <Link href="/login" className="lp2-btn lp2-btn-light">
                Try it with the demo account
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
            </div>
            <div className="lp2-story-card">
              <h3>The same invoice, paid twice</h3>
              <p>
                {MERIDIAN_STORY.vendor} invoiced <span className="mono">{MERIDIAN_STORY.firstInvoice}</span>{" "}
                on {MERIDIAN_STORY.firstDate}, then invoiced the same shipment again as{" "}
                <span className="mono">{MERIDIAN_STORY.secondInvoice}</span> on{" "}
                {MERIDIAN_STORY.secondDate} — <strong>{MERIDIAN_STORY.amount}</strong> both times,{" "}
                {MERIDIAN_STORY.gapDays}. The duplicate rule flags the pair, the knowledge graph
                shows the vendor behind both payments, and the finding cites both invoices by
                document and chunk. A human confirms it before it ever reaches a report.
              </p>
            </div>
          </div>
        </Reveal>
      </section>

      {/* ───────── How it works ───────── */}
      <section id="how" className="lp2-wrap lp2-section">
        <Reveal>
          <p className="lp2-eyebrow">Process</p>
          <h2 className="lp2-h2">How it works</h2>
          <div className="lp2-grid3 lp2-steps3">
            {HOW_IT_WORKS.map((s) => (
              <div key={s.n} className="lp2-card">
                <div className="lp2-num">{s.n}</div>
                <h3>{s.title}</h3>
                <p>{s.body}</p>
              </div>
            ))}
          </div>
        </Reveal>
      </section>

      {/* ───────── Security ───────── */}
      <section id="security" className="lp2-wrap lp2-section">
        <Reveal>
          <p className="lp2-eyebrow">Trust &amp; control</p>
          <h2 className="lp2-h2">Built so nothing slips through unseen</h2>
          <p className="lp2-sub">
            The controls auditors ask for first are already in the product — not a roadmap
            promise.
          </p>
          <div className="lp2-grid3">
            {SECURITY_ITEMS.map((item, i) => {
              const Icon = SECURITY_ICONS[i] ?? ShieldCheck;
              return (
                <div key={item.title} className="lp2-card">
                  <span className="lp2-icon">
                    <Icon size={20} aria-hidden="true" />
                  </span>
                  <h3>{item.title}</h3>
                  <p>{item.body}</p>
                </div>
              );
            })}
            <div className="lp2-card lp2-card-accent">
              <h3>See the controls in action</h3>
              <p>
                The demo workspace shows the audit trail, sign-off and guardrails on the same
                sample data as the Meridian story.
              </p>
              <Link href="/login" className="lp2-link">
                Try it with the demo account <ArrowRight size={15} aria-hidden="true" />
              </Link>
            </div>
          </div>
        </Reveal>
      </section>

      {/* ───────── The AI shows its work ───────── */}
      <section className="lp2-wrap lp2-section">
        <Reveal>
          <p className="lp2-eyebrow">Transparency</p>
          <h2 className="lp2-h2">The AI shows its work</h2>
          <p className="lp2-sub">
            Trust in an audit tool is earned in the open — every number below is measured in the
            product, and every agent step is visible while it happens.
          </p>
          <div className="lp2-grid2">
            {TRANSPARENCY.map((item) => (
              <div key={item.title} className="lp2-card">
                <h3>{item.title}</h3>
                <p>{item.body}</p>
              </div>
            ))}
          </div>
        </Reveal>
      </section>

      {/* ───────── Closing call to action ───────── */}
      <section className="lp2-bleed lp2-final">
        <Reveal>
          <div className="lp2-wrap lp2-final-inner">
            <h2>Findings you can stand behind.</h2>
            <p>
              Upload evidence, run a risk scan, and draft your first evidence-cited finding — all
              inside one engagement, with a human sign-off at every step.
            </p>
            <div className="lp2-cta-row lp2-center">
              <Link href="/login?intent=create" className="lp2-btn lp2-btn-dark">
                Create account
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
              <Link href="/login" className="lp2-btn lp2-btn-line">
                Sign in to meet Ray
              </Link>
            </div>
          </div>
        </Reveal>
      </section>
    </div>
  );
}
