import type { Metadata } from "next";
import type { ReactNode } from "react";
import { DM_Sans, JetBrains_Mono } from "next/font/google";

import { AppChrome } from "@/components/AppChrome";
import { getSessionPersona } from "@/server/session";
import "./globals.css";

// Databricks-style typeface: DM Sans (400/500/700) loaded via next/font/google,
// with Roboto/system fallbacks in tailwind.config.ts. The rendered face is DM Sans
// on every machine (it is a Google Font, unlike the proprietary Google Sans the
// previous stack named first) — do not claim it is Databricks' font, only that
// the layout, spacing and chrome match the Databricks workspace spec.
const dmSans = DM_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "700"],
  variable: "--font-dm-sans",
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
 * since the preference lives in localStorage, which isn't available to a server component.
 * Values: "light" | "dark" | "system" (follow the OS via matchMedia; a stored "system" with a
 * dark OS resolves to dark before paint, same as an explicit "dark"). */
const THEME_INIT_SCRIPT = `try{document.documentElement.classList.add('js');var t=localStorage.getItem('auditmind:theme');if(t==='dark'||(t==='system'&&window.matchMedia('(prefers-color-scheme: dark)').matches))document.documentElement.setAttribute('data-theme','dark');}catch(e){}`;

export default async function RootLayout({ children }: { children: ReactNode }) {
  const persona = await getSessionPersona();
  return (
    <html
      lang="en"
      className={`${dmSans.variable} ${jetbrainsMono.variable}`}
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="app-body">
        <AppChrome persona={persona}>{children}</AppChrome>
      </body>
    </html>
  );
}
