import type { Metadata } from "next";
import type { ReactNode } from "react";
import Link from "next/link";
import { Google_Sans_Code, Inter } from "next/font/google";

import { Providers } from "@/app/providers";
import { Avatar } from "@/components/ui";
import { CommandPalette } from "@/components/CommandPalette";
import { Footer } from "@/components/Footer";
import { Logo } from "@/components/Logo";
import { PageTransition } from "@/components/PageTransition";
import { Sidebar } from "@/components/Sidebar";
import { getSessionPersona } from "@/server/session";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });
const googleSansCode = Google_Sans_Code({
  subsets: ["latin"],
  variable: "--font-mono",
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

export default async function RootLayout({ children }: { children: ReactNode }) {
  const persona = await getSessionPersona();
  return (
    <html
      lang="en"
      className={`${inter.variable} ${googleSansCode.variable}`}
      // THEME_INIT_SCRIPT sets `data-theme` on this element before React hydrates, from
      // localStorage the server can't see — an intentional, expected mismatch between what the
      // server rendered and what's in the DOM by the time React hydrates, not a real bug for
      // React to warn about. suppressHydrationWarning is scoped to this one element/attribute
      // only, the documented pattern for exactly this "theme script" case (the same one
      // next-themes itself uses), not a blanket suppression of real hydration issues elsewhere.
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="app-body">
        <div className="app-frame">
          {persona ? <Sidebar /> : null}
          <div className="app-column">
            <header className="topbar">
              <div className="topbar-inner">
                <Link href={persona ? "/engagements" : "/"} className="hover:no-underline">
                  <Logo />
                </Link>
                <div className="flex flex-1 justify-center px-4">
                  {persona ? <CommandPalette /> : null}
                </div>
                {persona ? (
                  <div className="who">
                    <span className="who-meta">
                      <span className="block text-[13px] text-ink">{persona.displayName}</span>
                      <span className="block text-[11px] text-ink-muted">
                        {persona.tokenRoles.join(", ")}
                      </span>
                    </span>
                    <Avatar name={persona.displayName} />
                    <form action="/api/auth/logout" method="post">
                      <button className="btn h-9 px-4" type="submit">
                        Sign out
                      </button>
                    </form>
                  </div>
                ) : (
                  <Link href="/login" className="btn btn-primary hover:no-underline">
                    Sign in
                  </Link>
                )}
              </div>
            </header>
            <main className="main-content">
              <div className="shell py-8 pb-16">
                <Providers>
                  <PageTransition>{children}</PageTransition>
                </Providers>
              </div>
            </main>
            <Footer />
          </div>
        </div>
      </body>
    </html>
  );
}
