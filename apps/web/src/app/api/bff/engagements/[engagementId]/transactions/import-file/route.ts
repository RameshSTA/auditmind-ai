import { NextResponse } from "next/server";

import { apiFetch } from "@/server/api-client";
import { withSession } from "@/server/bff";
import type { TransactionFileImportResult } from "@/lib/types";

interface RouteContext {
  params: Promise<{ engagementId: string }>;
}

/** POST → import AP transactions from an uploaded CSV or XLSX file (multipart). */
export function POST(request: Request, context: RouteContext) {
  return withSession(async (persona) => {
    const { engagementId } = await context.params;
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
    const result = await apiFetch<TransactionFileImportResult>(
      persona,
      `/v1/engagements/${engagementId}/transactions/import-file`,
      { method: "POST", formData: outgoing },
    );
    return NextResponse.json(result, { status: 201 });
  });
}
