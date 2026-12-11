/**
 * Landing (Databricks-style) + Reveal + login step-transition tests.
 *
 * Rendered with `renderToString`, the same technique the other component
 * tests use — @testing-library/react is not installed in this repo, so
 * interaction is covered through the pure step decision
 * (`resolveEmailStep`) and the testable `observeOnce` helper instead of
 * simulated clicks. The landing page is rendered for real, with the
 * session mocked to signed-out so the redirect never fires.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import LandingPage from "../src/app/page";
import { Footer } from "../src/components/Footer";
import { LoginForm, resolveEmailStep } from "../src/components/LoginForm";
import {
  Reveal,
  StatCounter,
  formatCounterValue,
  observeOnce,
  prefersReducedMotion,
  supportsRevealObserver,
} from "../src/components/Reveal";
import { ssoNoteVisible } from "../src/lib/sso";

vi.mock("../src/server/session", () => ({
  getSessionPersona: async () => null,
}));

async function renderLanding(): Promise<string> {
  const element = await LandingPage();
  // renderToString inserts <!-- --> between text nodes and expressions;
  // strip them so assertions can match the copy as a reader sees it.
  return renderToString(element).replace(/<!-- -->/g, "");
}

function renderLogin(): string {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return renderToString(
    createElement(
      QueryClientProvider,
      { client },
      createElement(LoginForm, {
        initialMode: "signin",
        demoEmails: ["dev-auditor@example.dev"],
        demoPassword: "AuditMind!Demo2026",
      }),
    ),
  );
}

describe("landing hero + Meridian story", () => {
  it("does not label the product as an 'audit intelligence platform'", async () => {
    const html = await renderLanding();
    expect(html.toLowerCase()).not.toContain("audit intelligence platform");
  });

  it("keeps the sharp promise hero", async () => {
    const html = await renderLanding();
    expect(html).toContain("Every transaction tested.");
    expect(html).toContain("Every finding cited.");
    expect(html).toContain("Nothing reported until a human signs it");
  });

  it("tells the Meridian duplicate story with the real sample facts", async () => {
    const html = await renderLanding();
    expect(html).toContain("Meridian Logistics");
    expect(html).toContain("INV-10456");
    expect(html).toContain("9 February 2026");
    expect(html).toContain("INV-10461");
    expect(html).toContain("12 February 2026");
    expect(html).toContain("$2,321.70");
    expect(html).toContain("18 documents");
    expect(html).toContain("170 transactions");
  });

  it("counts the verified figures in the counter row", async () => {
    const html = await renderLanding();
    expect(html).toContain("100%");
    expect(html).toContain("of transactions tested — not a sample");
    expect(html).toContain("$2,321.70");
    expect(html).toContain("sample would have missed");
    expect(html).toContain("findings reach a report without a human signature");
  });
});

describe("landing security + transparency bands", () => {
  it("names every real security control", async () => {
    const html = await renderLanding();
    expect(html).toContain("Hash-chained audit trail");
    expect(html).toContain("Four-eyes sign-off");
    expect(html).toContain("PII redaction");
    expect(html).toContain("Guardrails");
    expect(html).toContain("Kill-switch");
  });

  it("shows the AI's work — evaluation, traces, model choice, guardrails", async () => {
    const html = await renderLanding();
    expect(html).toContain("The AI shows its work");
    expect(html).toContain("Standing evaluation");
    expect(html).toContain("Full agent traces");
    expect(html).toContain("Your choice of model");
    expect(html).toContain("Guardrails you can see");
  });

  it("carries no plan, pricing or subscription content at all", async () => {
    // First phase of creation: the landing sells the powerful tool, not a
    // price list. Any of these strings coming back means a pricing band
    // was re-added.
    const html = await renderLanding();
    expect(html).not.toContain("Pricing");
    expect(html).not.toContain("Starter");
    expect(html).not.toContain("Professional");
    expect(html).not.toContain("$79");
    expect(html).not.toContain("$149");
    expect(html).not.toContain("Per-engagement");
    expect(html).not.toContain("free trial");
    expect(html).not.toContain("billed annually");
    expect(html).not.toContain("subscription");
    expect(html).not.toContain("per user");
  });
});

describe("footer", () => {
  it("links Privacy Notice and Terms of Use to real pages", () => {
    const html = renderToString(createElement(Footer));
    expect(html).toContain("Privacy Notice");
    expect(html).toContain('href="/privacy"');
    expect(html).toContain("Terms of Use");
    expect(html).toContain('href="/terms"');
  });
});

describe("Reveal", () => {
  afterEach(() => {
    delete (globalThis as Record<string, unknown>).window;
    delete (globalThis as Record<string, unknown>).IntersectionObserver;
  });

  it("renders the same first paint on server and client when there is no observer", () => {
    // Hydration rule: the first render must be identical on server and
    // client, so it is `reveal` only — the effect reveals it immediately
    // after mount when there is nothing to observe with.
    expect(typeof IntersectionObserver).toBe("undefined");
    expect(supportsRevealObserver()).toBe(false);
    const html = renderToString(createElement(Reveal, null, "hello"));
    expect(html).toContain("hello");
    expect(html).toContain('class="reveal"');
    expect(html).not.toContain("reveal-visible");
  });

  it("starts hidden when an observer is available, until it intersects", () => {
    (globalThis as Record<string, unknown>).window = {
      matchMedia: () => ({ matches: false }),
    };
    (globalThis as Record<string, unknown>).IntersectionObserver = class {
      observe() {}
      disconnect() {}
    };
    expect(supportsRevealObserver()).toBe(true);
    const html = renderToString(createElement(Reveal, null, "hello"));
    expect(html).toContain("hello");
    expect(html).toContain('class="reveal"');
    expect(html).not.toContain("reveal-visible");
  });

  it("renders the same first paint on server and client when reduced motion is set", () => {
    // Same hydration rule as above: first paint is `reveal` only, and the
    // effect reveals it immediately after mount (no observer is used).
    (globalThis as Record<string, unknown>).window = {
      matchMedia: () => ({ matches: true }),
    };
    (globalThis as Record<string, unknown>).IntersectionObserver = class {
      observe() {}
      disconnect() {}
    };
    expect(prefersReducedMotion()).toBe(true);
    expect(supportsRevealObserver()).toBe(false);
    const html = renderToString(createElement(Reveal, null, "hello"));
    expect(html).toContain("hello");
    expect(html).toContain('class="reveal"');
    expect(html).not.toContain("reveal-visible");
  });

  it("reveals on intersection and disconnects after the first reveal", () => {
    type Entry = { isIntersecting: boolean };
    const instances: {
      callback: (entries: Entry[]) => void;
      options: IntersectionObserverInit;
      disconnected: boolean;
    }[] = [];
    (globalThis as Record<string, unknown>).IntersectionObserver = class {
      callback: (entries: Entry[]) => void;
      options: IntersectionObserverInit;
      disconnected = false;
      constructor(
        callback: (entries: Entry[]) => void,
        options: IntersectionObserverInit,
      ) {
        this.callback = callback;
        this.options = options;
        instances.push(this);
      }
      observe() {}
      disconnect() {
        this.disconnected = true;
      }
    };

    let revealed = 0;
    const fakeEl = {} as Element;
    const cleanup = observeOnce(fakeEl, () => {
      revealed += 1;
    });
    expect(instances).toHaveLength(1);
    expect(instances[0]?.options.threshold).toBe(0.15);

    // Not intersecting yet: nothing happens.
    instances[0]?.callback([{ isIntersecting: false }]);
    expect(revealed).toBe(0);
    expect(instances[0]?.disconnected).toBe(false);

    // Intersecting: reveal once, then disconnect.
    instances[0]?.callback([{ isIntersecting: true }]);
    expect(revealed).toBe(1);
    expect(instances[0]?.disconnected).toBe(true);
    cleanup();
  });
});

describe("StatCounter", () => {
  it("formats values with en-AU separators", () => {
    expect(formatCounterValue(100, 0)).toBe("100");
    expect(formatCounterValue(2321.7, 2)).toBe("2,321.70");
    expect(formatCounterValue(1577, 0)).toBe("1,577");
  });

  it("renders its final value on the server (reduced-motion / no-JS safe)", () => {
    const html = renderToString(
      createElement(StatCounter, {
        value: 2321.7,
        fractionDigits: 2,
        prefix: "$",
        label: "duplicate payment a 30-item sample would have missed",
      }),
    );
    expect(html).toContain("$2,321.70");
  });
});

describe("login step transition", () => {
  it("email step shows no password field and the step wrapper animates", () => {
    const html = renderLogin();
    expect(html).toContain("Continue with email");
    expect(html).not.toContain('type="password"');
    expect(html).toContain("view-enter");
  });

  it("valid email advances to the password step, anything else stays", () => {
    expect(resolveEmailStep("ramesh@company.com")).toBe("password");
    expect(resolveEmailStep("not-an-email")).toBe("email");
    expect(resolveEmailStep("")).toBe("email");
  });

  it("SSO buttons stay disabled with the plain note once providers load empty", () => {
    const html = renderLogin();
    expect(html).toContain("Continue with Google");
    expect(html).toContain("Continue with Microsoft");
    expect(html).toContain("disabled");
    // No provider configured in this deployment → the honest note shows.
    expect(ssoNoteVisible([])).toBe(true);
  });
});
