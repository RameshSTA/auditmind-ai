import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { PbcUploadResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string; requestId: string }>;
}

/** POST → upload a file for the request (multipart); prescreen runs on arrival. */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId, requestId } = await context.params;
    const incoming = await request.formData();
    const file = incoming.get("file");
    if (!(file instanceof File)) {
      return NextResponse.json(
        { title: "No file", status: 400, detail: "A 'file' field is required." },
        { status: 400 },
      );
    }
    const outgoing = new FormData();
    outgoing.append("file", file, file.name);
    const result = await apiFetch<PbcUploadResult>(
      persona,
      `/v1/engagements/${engagementId}/pbc/requests/${requestId}/upload`,
      { method: "POST", formData: outgoing },
    );
    return NextResponse.json(result);
  });
}
