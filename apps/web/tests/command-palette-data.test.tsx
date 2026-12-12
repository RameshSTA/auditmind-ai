// @vitest-environment jsdom
/**
 * The command palette searches real engagement data (findings, documents, vendors) as well as
 * pages and actions, and the login page only offers the published demo accounts where they exist.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

const mockPush = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/engagements/eng-1",
  useRouter: () => ({ push: mockPush }),
}));

const bffGet = vi.fn(async (path: string) => {
  if (path.endsWith("/findings"))
    return [
      { id: "f1", title: "Duplicate payment — Meridian Logistics", severity: "high", status: "confirmed" },
      { id: "f2", title: "Round dollar payments", severity: "low", status: "draft" },
    ];
  if (path.endsWith("/documents"))
    return [{ id: "d1", original_filename: "invoice-meridian-logistics-inv-10456.txt" }];
  if (path.endsWith("/knowledge-graph/vendors"))
    return [{ id: "v1", name: "Meridian Logistics", transaction_count: 48 }];
  return [];
});
vi.mock("../src/lib/client-api", () => ({ bffGet: (p: string) => bffGet(p) }));

import { CommandPalette } from "../src/components/CommandPalette";

beforeEach(() => {
  bffGet.mockClear();
  mockPush.mockClear();
});
afterEach(cleanup);

describe("command palette data search", () => {
  it("lists matching findings, documents and vendors, and navigates to the chosen one", async () => {
    render(<CommandPalette />);
    fireEvent.click(screen.getByRole("button", { name: /Search findings, documents, vendors and pages/ }));
    const input = await screen.findByRole("combobox");
    await act(async () => {
      fireEvent.change(input, { target: { value: "meridian" } });
    });
    await waitFor(() => expect(screen.getAllByRole("option").length).toBeGreaterThanOrEqual(3));
    expect(screen.getByText("Duplicate payment — Meridian Logistics")).toBeTruthy();
    expect(screen.getByText("invoice-meridian-logistics-inv-10456.txt")).toBeTruthy();
    expect(screen.getByText(/Vendor · 48 transactions/)).toBeTruthy();
    expect(screen.queryByText("Round dollar payments")).toBeNull();

    fireEvent.click(screen.getByText("Duplicate payment — Meridian Logistics"));
    expect(mockPush).toHaveBeenCalledWith("/engagements/eng-1/findings");
  });

  it("does not fetch data for a one-character query and says so when nothing matches", async () => {
    render(<CommandPalette />);
    fireEvent.click(screen.getByRole("button", { name: /Search findings/ }));
    const input = await screen.findByRole("combobox");
    await act(async () => {
      fireEvent.change(input, { target: { value: "m" } });
    });
    expect(bffGet).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.change(input, { target: { value: "zzzzqq" } });
    });
    await waitFor(() => expect(screen.getByText(/Nothing matches/)).toBeTruthy());
  });
});
