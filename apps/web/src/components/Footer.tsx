/**
 * AuditMind footer — "Follow us" row, link columns, and a bottom wordmark bar.
 * Only LinkedIn and GitHub link to Ramesh's real profiles; X / YouTube / Instagram
 * are shown as plain text, not fake links to accounts that don't exist.
 */
import Link from "next/link";

const FOLLOW_US = [
  { label: "X", href: null as string | null },
  { label: "LinkedIn", href: "https://www.linkedin.com/in/rameshsta" },
  { label: "GitHub", href: "https://github.com/RameshSTA" },
  { label: "YouTube", href: null as string | null },
  { label: "Instagram", href: null as string | null },
];

const COLUMNS: { heading: string; links: { label: string; href: string }[] }[] = [
  {
    heading: "Products",
    links: [
      { label: "Evidence search", href: "/engagements" },
      { label: "Risk & fraud detection", href: "/engagements" },
      { label: "Knowledge graph", href: "/engagements" },
      { label: "Ray", href: "/engagements" },
    ],
  },
  {
    heading: "Workspaces",
    links: [
      { label: "Dashboard", href: "/engagements" },
      { label: "Findings", href: "/engagements" },
      { label: "Reports", href: "/engagements" },
      { label: "Monitoring", href: "/monitoring" },
    ],
  },
  {
    heading: "Research",
    links: [
      { label: "Hybrid retrieval", href: "/engagements" },
      { label: "ML fraud ensemble", href: "/engagements" },
      { label: "Model validation", href: "/engagements" },
      { label: "Evaluation", href: "/engagements" },
    ],
  },
  {
    heading: "Responsibility",
    links: [
      { label: "Human sign-off", href: "/engagements" },
      { label: "Audit trail", href: "/engagements" },
      { label: "Access control", href: "/settings" },
      { label: "Settings", href: "/settings" },
    ],
  },
  {
    heading: "Legal",
    links: [
      { label: "Privacy Notice", href: "/privacy" },
      { label: "Terms of Use", href: "/terms" },
      { label: "Trust Centre", href: "/trust-centre" },
    ],
  },
  {
    heading: "About",
    links: [
      { label: "AuditMind AI", href: "/" },
      { label: "Sign in", href: "/login" },
      { label: "Create account", href: "/login?intent=create" },
      { label: "Built by Ramesh Shrestha", href: "https://github.com/RameshSTA" },
    ],
  },
];

export function Footer() {
  return (
    <footer className="site-footer border-t border-line bg-paper">
      <div className="shell py-10">
        <p className="text-sm font-medium text-ink">Follow us</p>
        <div className="mt-3 flex flex-wrap items-center gap-5">
          {FOLLOW_US.map((item) =>
            item.href ? (
              <a
                key={item.label}
                href={item.href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-sm text-ink-secondary hover:text-brand hover:underline"
              >
                {item.label}
              </a>
            ) : (
              <span key={item.label} className="text-sm text-ink-muted">
                {item.label}
              </span>
            ),
          )}
        </div>

        <div className="mt-10 grid grid-cols-2 gap-8 sm:grid-cols-3 lg:grid-cols-6">
          {COLUMNS.map((col) => (
            <div key={col.heading}>
              <p className="text-sm font-medium text-ink">{col.heading}</p>
              <ul className="mt-3 grid gap-2.5">
                {col.links.map((link) => (
                  <li key={link.label}>
                    <Link
                      href={link.href}
                      className="text-sm text-ink-secondary hover:text-brand hover:underline"
                    >
                      {link.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        <div className="mt-10 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-6">
          <span className="text-lg font-medium tracking-tight text-ink">
            AuditMind <span className="text-brand">AI</span>
          </span>
          <span className="text-sm text-ink-muted">
            © 2026 AuditMind AI · Built by Ramesh Shrestha · Every finding traceable to source
            evidence, signed off by a human.
          </span>
        </div>
      </div>
    </footer>
  );
}
