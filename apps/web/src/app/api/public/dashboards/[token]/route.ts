import { NextResponse } from "next/server";

import type { DashboardConfig, DashboardData } from "@/lib/types";

const API_BASE_URL = process.env.AUDITMIND_API_BASE_URL ?? "http://localhost:8000";

interface RouteContext {
  params: Promise<{ token: string }>;
}

/**
 * GET → the read-only view of a shared dashboard, gated by its token alone.
 * This is the one BFF route without `withSession`: the token *is* the
 * credential, and the API endpoint behind it returns aggregates only — never
 * raw rows. An unshared or unknown token is a 404, never a redirect to login
 * (there is no account to log in with for a share link).
 */
export async function GET(_request: Request, context: RouteContext) {
  const { token } = await context.params;
  const response = await fetch(
    `${API_BASE_URL}/v1/dashboards/shared/${encodeURIComponent(token)}`,
    { headers: { Accept: "application/json" }, cache: "no-store" },
  );
  if (!response.ok) {
    return NextResponse.json(
      { error: "Shared dashboard not found." },
      { status: response.status === 404 ? 404 : 502 },
    );
  }
  const result = (await response.json()) as {
    dashboard: DashboardConfig;
    data: DashboardData;
  };
  return NextResponse.json(result);
}
