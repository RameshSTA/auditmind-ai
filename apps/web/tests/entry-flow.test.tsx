/**
 * Entry-flow tests: the two-step login, the "land straight
 * in the workspace" redirect, the workspace-home greeting, and the governance
 * deep link. Pure helpers are tested directly; the login card and workspace
 * home are rendered with `renderToString`, the same technique the other
 * component tests use (no @testing-library in this repo).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { LoginForm } from "../src/components/LoginForm";
import { Logo } from "../src/components/Logo";
import { WorkspaceHome } from "../src/components/WorkspaceHome";
import { parseGovernanceTab } from "../src/lib/governance";
import {
  firstName,
  formatWelcomeDate,
  isValidEmailAddress,
  resolveEngagementsLanding,
} from "../src/lib/login-flow";
import type { Membership } from "../src/lib/types";

function renderWithQuery(ui: React.ReactElement): string {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return renderToString(
    createElement(QueryClientProvider, { client }, ui),
  );
}

const MEMBERSHIP = (id: string): Membership => ({
  engagement_id: id,
  name: `Engagement ${id}`,
  role: "Auditor",
});

describe("isValidEmailAddress", () => {
  it("accepts a normal work email", () => {
    expect(isValidEmailAddress("dev-auditor@example.dev")).toBe(true);
    expect(isValidEmailAddress(" ramesh@company.com ")).toBe(true);
  });

  it("rejects missing parts", () => {
    expect(isValidEmailAddress("")).toBe(false);
    expect(isValidEmailAddress("not-an-email")).toBe(false);
    expect(isValidEmailAddress("no-domain@")).toBe(false);
    expect(isValidEmailAddress("@no-local.com")).toBe(false);
    expect(isValidEmailAddress("a@b")).toBe(false);
    expect(isValidEmailAddress("two@@example.com")).toBe(false);
    expect(isValidEmailAddress("space in@example.com")).toBe(false);
  });
});

describe("resolveEngagementsLanding", () => {
  it("redirects straight into the one engagement", () => {
    expect(resolveEngagementsLanding([MEMBERSHIP("eng-1")])).toEqual({
      engagementId: "eng-1",
    });
  });

  it("redirects into the first engagement when there are several", () => {
    expect(resolveEngagementsLanding([MEMBERSHIP("a"), MEMBERSHIP("b")])).toEqual({
      engagementId: "a",
    });
  });

  it("does not redirect with no engagements or a failed lookup", () => {
    expect(resolveEngagementsLanding([])).toBeNull();
    expect(resolveEngagementsLanding(null)).toBeNull();
  });
});

describe("firstName / formatWelcomeDate", () => {
  it("takes the first token of the display name", () => {
    expect(firstName("Ramesh Shrestha")).toBe("Ramesh");
    expect(firstName("Ramesh")).toBe("Ramesh");
  });

  it("formats the home date", () => {
    expect(formatWelcomeDate(new Date(2026, 11, 3))).toBe("Dec 3, 2026");
  });
});

describe("parseGovernanceTab", () => {
  it("accepts every real tab, including the sign-off deep link", () => {
    expect(parseGovernanceTab("signoff")).toBe("signoff");
    expect(parseGovernanceTab("killswitch")).toBe("killswitch");
  });

  it("falls back to the audit trail for unknown or missing values", () => {
    expect(parseGovernanceTab("nonsense")).toBe("audit");
    expect(parseGovernanceTab(undefined)).toBe("audit");
    expect(parseGovernanceTab(null)).toBe("audit");
  });
});

describe("LoginForm (two-step card)", () => {
  const html = renderWithQuery(
    createElement(LoginForm, {
      initialMode: "signin",
      demoEmails: ["dev-auditor@example.dev"],
      demoPassword: "AuditMind!Demo2026",
    }),
  );

  it("shows the Log in heading and the SSO buttons first", () => {
    expect(html).toContain("Log in");
    expect(html).toContain("Continue with Google");
    expect(html).toContain("Continue with Microsoft");
  });

  it("does NOT present the SSO buttons as working before providers load", () => {
    // Before the providers fetch resolves, both buttons are disabled and no provider is
    // presented as working (the gating rule itself is covered in tests/auth-wave.test.ts).
    expect(html).toContain("disabled");
  });

  it("has no password field on the first step — email first", () => {
    expect(html).toContain("Continue with email");
    expect(html).not.toContain('type="password"');
  });

  it("links the footer pages instead of dead links", () => {
    expect(html).toContain('href="/privacy"');
    expect(html).toContain('href="/terms"');
    expect(html).toContain("Privacy Notice");
    expect(html).toContain("Terms of Use");
  });
});

describe("Logo", () => {
  it("is the name only: a two-tone wordmark with no icon", () => {
    const html = renderToString(createElement(Logo, { size: 28 }));
    expect(html).toContain("Evid");
    expect(html).toContain("line");
    expect(html).toContain('aria-label="Evidline"');
    expect(html).not.toContain("<svg");
  });
});

describe("WorkspaceHome", () => {
  const html = renderToString(
    createElement(WorkspaceHome, {
      firstName: "Ramesh",
      dateLabel: "Dec 3, 2026",
      engagementId: "eng-1",
      engagementName: "Demo Engagement",
    }),
  );

  it("greets by first name with the date", () => {
    // renderToString inserts a <!-- --> comment between the literal text and
    // the {firstName} expression, so assert on the two parts.
    expect(html).toContain("Welcome back,");
    expect(html).toContain("Ramesh");
    expect(html).toContain("Dec 3, 2026");
  });

  it("links every suggested step to a real surface", () => {
    expect(html).toContain("#doc-upload");
    expect(html).toContain("/engagements/eng-1/workspace/investigations");
    expect(html).toContain("/engagements/eng-1/workspace/governance?tab=signoff");
    expect(html).toContain("/engagements/eng-1/ray");
    expect(html).toContain("Meridian");
    expect(html).toContain("$2,321.70");
  });
});
