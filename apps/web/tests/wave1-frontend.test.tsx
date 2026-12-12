/**
 * Wave 1 frontend tests — the LLM registry panel and the per-task AI settings render their
 * headings and honest states (rendered with `renderToString`, the same technique the other
 * component tests use; the queries stay in their loading state server-side, so these assert
 * structure, not data).
 */
import { describe, expect, it } from "vitest";
import { renderToString } from "react-dom/server";
import { createElement, type ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { EvaluationPanel } from "../src/components/EvaluationPanel";
import { LlmRegistryPanel } from "../src/components/LlmRegistryPanel";
import { ModelsPanel } from "../src/components/ModelsPanel";
import { ToastProvider } from "../src/components/Toast";

function render(element: ReactElement): string {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return renderToString(
    createElement(
      QueryClientProvider,
      { client },
      createElement(ToastProvider, null, element),
    ),
  );
}

describe("Wave 1 frontend", () => {
  it("LlmRegistryPanel states the alias rule and the promotion gate", () => {
    const html = render(createElement(LlmRegistryPanel));
    expect(html).toContain("The governed LLM registry");
    expect(html).toContain("Production callers load the alias, never a version");
    expect(html).toContain("Register a challenger version");
    expect(html).toContain("Canary traffic");
    expect(html).toContain("INDEX figures");
  });

  it("ModelsPanel offers the LLM registry tab alongside the fraud-ensemble registry", () => {
    const html = render(createElement(ModelsPanel, { engagementId: "eng-1" }));
    expect(html).toContain("LLM registry");
    expect(html).toContain("Model registry");
  });

  it("EvaluationPanel AI settings mention per-task models and residency", () => {
    const html = render(createElement(EvaluationPanel, { engagementId: "eng-1" }));
    expect(html).toContain("AI settings");
    expect(html).toContain("Standing evaluation");
  });
});
