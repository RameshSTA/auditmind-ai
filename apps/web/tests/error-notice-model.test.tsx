// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import { ErrorNotice } from "../src/components/ui";
import { BffError } from "../src/lib/client-api";

afterEach(cleanup);

describe("ErrorNotice", () => {
  it("says the AI model is not connected instead of telling the user to retry", () => {
    const problem = {
      type: "https://auditmind.ai/errors/llm-provider-not-configured",
      title: "Service Unavailable",
      status: 503,
      detail: "No ANTHROPIC_API_KEY is set in the environment.",
      trace_id: "abc123",
    };
    render(<ErrorNotice error={new BffError(503, problem)} />);
    expect(screen.getByText("AI model not connected")).toBeTruthy();
    expect(screen.getByText(/ask your workspace administrator/i)).toBeTruthy();
    expect(screen.queryByText(/Try again in a moment/)).toBeNull();
    expect(screen.getByText(/trace: abc123/)).toBeTruthy();
  });

  it("keeps the generic wording for other server faults", () => {
    render(<ErrorNotice error={new BffError(500, null)} />);
    expect(screen.getByText("That didn’t work on our side")).toBeTruthy();
  });
});
