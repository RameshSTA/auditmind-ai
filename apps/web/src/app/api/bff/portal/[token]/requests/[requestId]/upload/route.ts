import { NextResponse } from "next/server";

import { portalFetch } from "@/app/api/bff/portal/portalFetch";
import type { PbcUploadResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ token: string; requestId: string }>;
}

/** POST → the client uploads a file (multipart); prescreen runs on arrival. */
export function POST(request: Request, context: RouteContext) {
  return (async () => {
    const { token, requestId } = await context.params;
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
    return portalFetch<PbcUploadResult>(
      `/v1/pbc/portal/${encodeURIComponent(token)}/requests/${encodeURIComponent(requestId)}/upload`,
      { method: "POST", body: outgoing },
    );
  })();
}
