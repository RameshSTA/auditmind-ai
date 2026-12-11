"use client";

import { useEffect, useState, type ReactNode } from "react";
import { ArrowRight, FileSearch, FileUp, ShieldCheck, Sparkles } from "lucide-react";
import Link from "next/link";

import { formatWelcomeDate } from "@/lib/login-flow";
import { WORKSPACE_SECTIONS } from "@/lib/workspace";

/**
 * Workspace home — the AuditMind landing inside an engagement: "Welcome
 * back, Ramesh" with today's date, then the suggested next steps, each one a
 * real link to a real surface. No counts are shown here that the server did
 * not measure: the cards promise the next step, not a number.
 *
 * Presentational on purpose: the page (a server component) fetches the
 * greeting data and passes it in, so this renders in a unit test with no
 * session, no router and no API. The date arrives server-computed and the
 * browser corrects it after mount (see below), so the first render is
 * identical on server and client.
 */
export function WorkspaceHome({
  firstName,
  dateLabel,
  engagementId,
  engagementName,
}: {
  firstName: string;
  dateLabel: string;
  engagementId: string;
  engagementName: string;
}) {
  const base = `/engagements/${engagementId}`;
  // The server renders its own timezone's date; the browser corrects it
  // after mount so a user far from the server never sees yesterday's date
  // for half the day. First render uses the prop, so no hydration mismatch.
  const [date, setDate] = useState(dateLabel);
  useEffect(() => {
    setDate(formatWelcomeDate(new Date()));
  }, []);
  return (
    <div>
      <p className="kicker">{date}</p>
      <h1 className="mt-1 mb-1">Welcome back, {firstName}</h1>
      <p className="lede mb-5">
        {engagementName} — pick up where you left off, or start the next step below.
      </p>
      <h2 className="mb-2 text-base font-medium text-ink">Get started</h2>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <HomeCard
          icon={<FileUp size={20} aria-hidden="true" />}
          title="Upload evidence"
          body="Add invoices, contracts and bank statements — deduplicated and searchable on arrival."
          href={`${base}#doc-upload`}
        />
        <HomeCard
          icon={<FileSearch size={20} aria-hidden="true" />}
          title="Open the Meridian investigation"
          body="The agent investigation into the duplicate Meridian payment — INV-10456 and INV-10461, $2,321.70, three days apart."
          href={`${base}/workspace/investigations`}
        />
        <HomeCard
          icon={<ShieldCheck size={20} aria-hidden="true" />}
          title="Review the sign-off queue"
          body="Draft findings waiting for the mandatory human sign-off before they can reach a report."
          href={`${base}/workspace/governance?tab=signoff`}
        />
        <HomeCard
          icon={<Sparkles size={20} aria-hidden="true" />}
          title="Ask Ray"
          body="Ask about this engagement — Ray answers only from the evidence, with a citation for every claim."
          href={`${base}/ray`}
        />
      </div>

      <h2 className="mb-2 mt-8 text-base font-medium text-ink">Browse the workspace</h2>
      <div className="card overflow-hidden p-0">
        <table className="w-full text-left text-sm" aria-label="Workspace areas">
          <thead>
            <tr className="border-b border-line text-ink-muted">
              <th className="px-4 py-2 font-medium">Name</th>
              <th className="px-4 py-2 font-medium">Description</th>
            </tr>
          </thead>
          <tbody>
            {WORKSPACE_SECTIONS.filter((s) => s.key !== "workspace").map((s) => {
              const Icon = s.icon;
              return (
                <tr key={s.key} className="border-b border-line last:border-0 hover:bg-surface">
                  <td className="px-4 py-2">
                    <Link
                      href={s.href(engagementId)}
                      className="inline-flex items-center gap-2 font-medium text-brand no-underline"
                    >
                      <Icon size={15} aria-hidden="true" />
                      {s.label}
                    </Link>
                  </td>
                  <td className="px-4 py-2 text-ink-muted">{s.description}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function HomeCard({
  icon,
  title,
  body,
  href,
}: {
  icon: ReactNode;
  title: string;
  body: string;
  href: string;
}) {
  return (
    <Link href={href} className="card workspace-home-card no-underline">
      <div className="flex items-start gap-3">
        <span className="text-brand">{icon}</span>
        <span>
          <span className="block text-lg font-medium text-ink">{title}</span>
          <span className="muted mt-1 block">{body}</span>
          <span className="mt-3 inline-flex items-center gap-1 text-sm font-medium text-brand">
            Open
            <ArrowRight size={15} strokeWidth={2} aria-hidden="true" />
          </span>
        </span>
      </div>
    </Link>
  );
}
