import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { Roboto, JetBrains_Mono } from "next/font/google";

import { Providers } from "@/app/providers";
import { Avatar } from "@/components/ui";
import { CommandPalette } from "@/components/CommandPalette";
import { Footer } from "@/components/Footer";
import { Logo } from "@/components/Logo";
import { PageTransition } from "@/components/PageTransition";
import { Sidebar } from "@/components/Sidebar";
import { getSessionPersona } from "@/server/session";
import "./globals.css";

// Google AI format: Google Sans (400/500/700) first in the stack, Roboto/Arial
// fallback. Google Sans is proprietary and is NOT in the Google Fonts catalog,
// so next/font/google cannot load it (no `Google_Sans` export in Next 15.1) —
// Roboto is the loaded face, and the CSS stack in tailwind.config.ts still
// tries "Google Sans" first, so a machine that has it installed renders it.
// This is documented in OPTIMISATION_NOTES.md §3; do not claim the rendered
// font is literally Google Sans on a machine without it installed.
const googleSans = Roboto({
  subsets: ["latin"],
  weight: ["400", "500", "700"],
  variable: "--font-google-sans",
  display: "swap",
});
const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "AuditMind AI",
  description:
    "AuditMind AI is an enterprise audit intelligence platform: full-population evidence review, AI-assisted risk scoring, and fraud detection with every finding traceable to source evidence.",
};

/** Reads the stored theme preference (SettingsPanel.tsx writes it) and applies it before first
 * paint — a blocking inline script is the only way to avoid a light-then-dark flash on load,
 * since the preference lives in localStorage, which isn't available to a server component. */
const THEME_INIT_SCRIPT = `try{var t=localStorage.getItem('auditmind:theme');if(t==='dark')document.documentElement.setAttribute('data-theme','dark');}catch(e){}`;

// Google AI header nav: plain text links to real routes only — no dead links.
const HEADER_NAV = [
  { label: "Products", href: "/engagements" },
  { label: "Workspaces", href: "/engagements" },
  { label: "Monitoring", href: "/monitoring" },
  { label: "Research", href: "/engagements" },
  { label: "Responsibility", href: "/settings" },
  { label: "About", href: "/" },
];

export default async function RootLayout({ children }: { children: ReactNode }) {
  const persona = await getSessionPersona();
  return (
    <html
      lang="en"
      className={`${googleSans.variable} ${jetbrainsMono.variable}`}
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="app-body">
        <header className="topbar">
          <div className="shell">
            <Link href={persona ? "/engagements" : "/"} aria-label="AuditMind AI home">
              <Logo />
            </Link>
            <nav aria-label="Google AI style header" className="header-nav">
              {HEADER_NAV.map((item) => (
                <Link key={item.label} href={item.href}>
                  {item.label}
                </Link>
              ))}
            </nav>
            {persona ? <CommandPalette /> : null}
            <div className="flex-1" />
            {persona ? (
              <div className="who">
                <Avatar name={persona.displayName} />
                <span>
                  {persona.displayName}
                  <span className="mono ml-2 text-ink-muted">{persona.tokenRoles.join(", ")}</span>
                </span>
                <form action="/api/auth/logout" method="post">
                  <button className="btn px-2.5 py-1.5" type="submit">
                    Sign out
                  </button>
                </form>
              </div>
            ) : (
              <Link href="/login" className="btn btn-primary px-5 py-2">
                Sign in
              </Link>
            )}
          </div>
        </header>
        <div className="app-main-row">
          {persona ? <Sidebar /> : null}
          <main className="main-content">
            <div className="shell py-10 pb-16">
              <Providers>
                <PageTransition>{children}</PageTransition>
              </Providers>
            </div>
          </main>
        </div>
        <Footer />
      </body>
    </html>
  );
}
