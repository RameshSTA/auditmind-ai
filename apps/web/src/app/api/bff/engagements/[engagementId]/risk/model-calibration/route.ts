import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { ModelCalibration } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** GET → calibration: score deciles against the human-confirmed true-positive rate in each decile. */
export function GET(_request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
    const calibration = await apiFetch<ModelCalibration>(
      persona,
      `/v1/engagements/${engagementId}/risk/model-calibration`,
    );
    return NextResponse.json(calibration);
  });
}
